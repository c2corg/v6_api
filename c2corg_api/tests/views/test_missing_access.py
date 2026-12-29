from dataclasses import dataclass

import pytest

from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.association import Association
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.missing_access import DismissedMissingAccess
from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.tests import auth_headers
from c2corg_api.views import missing_access
from c2corg_api.views.document import create_new_version
from c2corg_api.views.missing_access import TRACKS_PER_ROUTE

PREFIX = '/documents/missing-access'
SITES = '?kind=climbing_sites'
X, Y = 635956, 5723604


@dataclass
class Docs:
    """The documents of the tests, built by `docs`."""

    access: Waypoint
    far_access: Waypoint
    summit: Waypoint
    hut: Waypoint
    route: Route
    used_route: Route


def _point(dx=0):
    return f'SRID=3857;POINT({X + dx} {Y})'


def _add(session, document):
    session.add(document)
    session.flush()
    return document


def _waypoint(session, waypoint_type, title, dx=0, **kwargs):
    return _add(
        session,
        Waypoint(
            waypoint_type=waypoint_type,
            elevation=1000,
            geometry=DocumentGeometry(geom=_point(dx)),
            locales=[WaypointLocale(lang='fr', title=title)],
            **kwargs,
        ),
    )


def _route(
    session, title, *parents, activities=('hiking',), track=None, main_waypoint=None
):
    route = _add(
        session,
        Route(
            activities=list(activities),
            main_waypoint_id=main_waypoint and main_waypoint.document_id,
            geometry=DocumentGeometry(geom=_point(), geom_detail=track),
            locales=[RouteLocale(lang='fr', title=title, title_prefix='Sommet')],
        ),
    )
    for parent in parents:
        _link(session, parent, route)
    return route


def _link(session, parent, child):
    return _add(session, Association.create(parent, child))


@pytest.fixture
def docs(session) -> Docs:
    access = _waypoint(
        session, 'access', 'Parking', 1000, public_transportation_rating='good service'
    )
    # 100 km away
    far_access = _waypoint(session, 'access', 'Loin', 150000)
    summit = _waypoint(session, 'summit', 'Sommet')
    hut = _waypoint(session, 'hut', 'Refuge')
    route = _route(session, 'Voie normale', summit)
    used_route = _route(session, 'Arête', summit)
    outing = _add(
        session,
        Outing(activities=['hiking'], date_start='2026-01-01', date_end='2026-01-01'),
    )
    _link(session, used_route, outing)
    return Docs(access, far_access, summit, hut, route, used_route)


def _list(client, query='', status=200, username='moderator'):
    return client.get(
        PREFIX + query, headers=auth_headers(username=username), status=status
    ).json


def _ids(client, query=''):
    return [d['document_id'] for d in _list(client, query)['documents']]


def _post(client, action, body, status=200, username='moderator'):
    return client.post_json(
        f'{PREFIX}/{action}',
        body,
        headers=auth_headers(username=username),
        status=status,
    )


def test_routes(client, docs):
    body = _list(client)

    # the most used first
    assert body['total'] == 2
    assert [d['document_id'] for d in body['documents']] == [
        docs.used_route.document_id,
        docs.route.document_id,
    ]
    document = body['documents'][0]
    assert document['document_type'] == 'r'
    assert document['title'] == 'Arête'
    assert document['title_prefix'] == 'Sommet'
    assert document['activities'] == ['hiking']
    assert document['uses'] == 1
    assert body['documents'][1]['uses'] == 0
    assert document['dismissed'] is None
    assert '"Point"' in document['geometry']['geom']


def test_suggestions(client, docs):
    (suggestion,) = _list(client)['documents'][0]['suggestions']

    # not the far one
    assert suggestion['access_of'] is None
    assert suggestion['document_id'] == docs.access.document_id
    assert suggestion['title'] == 'Parking'
    assert suggestion['elevation'] == 1000
    assert suggestion['public_transportation_rating'] == 'good service'
    # 1000 m in Web Mercator, at 45.6 degrees of latitude
    assert suggestion['distance_km'] == pytest.approx(0.7, abs=0.01)


def test_suggestions_from_the_start_of_the_track(client, session, docs):
    near_start = _waypoint(session, 'access', 'Départ', 5000)
    route = _route(
        session,
        'Avec trace',
        docs.summit,
        track=f'SRID=3857;LINESTRING({X + 5000} {Y}, {X} {Y})',
    )

    document = next(
        d for d in _list(client)['documents'] if d['document_id'] == route.document_id
    )
    assert [s['document_id'] for s in document['suggestions']] == [
        near_start.document_id,
        docs.access.document_id,
    ]
    assert document['suggestions'][0]['distance_km'] == 0


def _outing(session, *routes, track=None):
    outing = _add(
        session,
        Outing(
            activities=['hiking'],
            date_start='2026-01-01',
            date_end='2026-01-02',
            geometry=DocumentGeometry(geom=_point(), geom_detail=track),
            locales=[OutingLocale(lang='fr', title='Sortie')],
        ),
    )
    for route in routes:
        _link(session, route, outing)
    return outing


def _line(*dx):
    return 'LINESTRING(' + ', '.join(f'{X + x} {Y}' for x in dx) + ')'


def _document(client, route):
    return next(
        d for d in _list(client)['documents'] if d['document_id'] == route.document_id
    )


@pytest.mark.parametrize(
    ('track', 'near_the_other'),
    [
        # ends near the other access, which counts it too, but starts here
        (_line(9900, 0), 2),
        # started late
        (_line(5000, 10100), 0),
        # in two parts
        (
            f'MULTILINESTRING(({X + 9900} {Y}, {X + 9000} {Y}), '
            f'({X} {Y}, {X} {Y + 9}))',
            2,
        ),
    ],
)
def test_suggestions_of_the_tracks_first(client, session, docs, track, near_the_other):
    start = _waypoint(session, 'access', 'Départ', 10000)
    for _ in range(2):
        _outing(session, docs.route, track=f'SRID=3857;{track}')

    document = _document(client, docs.route)
    assert [(s['document_id'], s['outings']) for s in document['suggestions']] == [
        (start.document_id, 2),
        (docs.access.document_id, near_the_other),
    ]
    assert document['outings_without_access'] == []


def test_tracks_count_for_all_the_accesses_they_are_near(client, session, docs):
    # 0.7 km and 0.35 km from the start of the tracks, at this latitude
    near = _waypoint(session, 'access', 'Hameau', 500)
    # near the end only
    end = _waypoint(session, 'access', 'Arrivée', 8000)
    away = _waypoint(session, 'access', 'Ailleurs', 5000)
    for dx in (4000, 8000):
        _outing(session, docs.route, track=f'SRID=3857;{_line(0, dx)}')
    # near none
    _outing(session, docs.route, track=f'SRID=3857;{_line(20000, 21000)}')

    suggestions = _document(client, docs.route)['suggestions']
    assert [
        (s['document_id'], s['outings'], s['outings_with_track']) for s in suggestions
    ] == [
        (near.document_id, 2, 3),
        (docs.access.document_id, 2, 3),
        (away.document_id, 1, 3),
        (end.document_id, 1, 3),
    ]


def test_access_near_both_ends_counts_an_outing_once(client, session, docs):
    _outing(session, docs.route, track=f'SRID=3857;{_line(1000, 5000, 900)}')

    (access,) = _document(client, docs.route)['suggestions']
    assert (access['outings'], access['outings_with_track']) == (1, 1)


def test_the_access_tracks_start_from_first(client, session, docs):
    """Among as many outings: not the nearest of the route."""
    # the route is at 0, the tracks start at 1100
    start = _waypoint(session, 'access', 'Départ', 1100)
    _outing(session, docs.route, track=f'SRID=3857;{_line(1100, 5000)}')

    suggestions = _document(client, docs.route)['suggestions']
    assert [(s['document_id'], s['outings']) for s in suggestions] == [
        (start.document_id, 1),
        (docs.access.document_id, 1),
    ]


def test_suggestion_of_the_tracks_not_among_the_nearest(client, session, docs):
    _outing(session, docs.route, track=f'SRID=3857;{_line(150000, 0)}')

    first, second = _document(client, docs.route)['suggestions']
    assert (first['document_id'], first['outings']) == (docs.far_access.document_id, 1)
    assert first['distance_km'] == pytest.approx(105, abs=1)
    assert second['document_id'] == docs.access.document_id


def test_tracks_without_access(client, session, docs):
    outings = [
        _outing(session, docs.route, track=f'SRID=3857;{_line(5000, 6000)}')
        for _ in range(4)
    ]
    # without a track: tells nothing
    _outing(session, docs.used_route)

    # the last ones
    assert _document(client, docs.route)['outings_without_access'] == [
        {
            'document_id': o.document_id,
            'title': 'Sortie',
            'date_start': '2026-01-01',
            'date_end': '2026-01-02',
        }
        for o in outings[:0:-1]
    ]
    assert _document(client, docs.used_route)['outings_without_access'] == []

    # one is near an access
    _outing(session, docs.route, track=f'SRID=3857;{_line(1000, 6000)}')
    document = _document(client, docs.route)
    assert document['outings_without_access'] == []
    assert document['suggestions'][0]['outings'] == 1


def test_outing_deleted_since_its_track_was_read(client, session, docs, monkeypatch):
    track = f'SRID=3857;{_line(5000, 6000)}'
    deleted, kept = (_outing(session, docs.route, track=track) for _ in range(2))
    outing_dates = missing_access._outing_dates
    monkeypatch.setattr(
        missing_access,
        '_outing_dates',
        lambda ids: outing_dates([i for i in ids if i != deleted.document_id]),
    )

    outings = _document(client, docs.route)['outings_without_access']
    assert [o['document_id'] for o in outings] == [kept.document_id]


def test_empty_tracks_are_not_counted(client, session, docs):
    _outing(session, docs.route, track=f'SRID=3857;{_line(1000, 6000)}')
    for _ in range(TRACKS_PER_ROUTE):
        _outing(session, docs.route, track='SRID=3857;LINESTRING EMPTY')

    document = _document(client, docs.route)
    assert document['suggestions'][0]['outings'] == 1
    assert document['outings_without_access'] == []


def test_tracks_of_several_routes(client, session, docs):
    for dx in (1000, 5000):
        _outing(
            session,
            docs.route,
            docs.used_route,
            track=f'SRID=3857;{_line(dx, dx + 1000)}',
        )

    for document in _list(client)['documents']:
        assert [s['outings'] for s in document['suggestions']] == [0]
        assert document['outings_without_access'] == []


def test_waterfall_of_a_redirected_route(client, session, docs):
    waterfall = _waypoint(session, 'waterfall', 'Cascade')
    route = _route(
        session,
        'Glace',
        waterfall,
        activities=['ice_climbing'],
        main_waypoint=waterfall,
    )
    assert _ids(client, SITES) == [waterfall.document_id]

    route.redirects_to = docs.route.document_id
    session.flush()
    assert _ids(client, SITES) == []


def test_route_with_access(client, session, docs):
    _link(session, docs.access, docs.route)
    assert _ids(client) == [docs.used_route.document_id]


@pytest.mark.parametrize('waypoint_type', ['hut', 'base_camp', 'summit'])
def test_access_of_another_waypoint(client, session, docs, waypoint_type):
    """The access of the hut is not enough, even as the main waypoint."""
    waypoint = _waypoint(session, waypoint_type, 'Étape')
    _link(session, docs.access, waypoint)
    route = _route(session, 'Par étape', waypoint, main_waypoint=waypoint)
    assert route.document_id in _ids(client)


@pytest.mark.parametrize(
    ('waypoint_type', 'activity', 'route_listed', 'site_listed'),
    [
        ('climbing_outdoor', 'rock_climbing', False, True),
        # it has an address
        ('climbing_indoor', 'rock_climbing', False, False),
        ('waterfall', 'ice_climbing', False, True),
        # a hike to a waterfall
        ('waterfall', 'hiking', True, False),
    ],
)
def test_route_of_a_climbing_site(
    client, session, docs, waypoint_type, activity, route_listed, site_listed
):
    """The access is missing on the site, not on each of its routes."""
    site = _waypoint(session, waypoint_type, 'Site')
    route = _route(session, 'Voie', site, activities=[activity], main_waypoint=site)
    assert (route.document_id in _ids(client)) is route_listed
    assert _ids(client, SITES) == ([site.document_id] if site_listed else [])


@pytest.mark.parametrize('access_is_parent', [True, False])
def test_climbing_sites(client, session, docs, access_is_parent):
    site = _waypoint(session, 'climbing_outdoor', 'Site')
    unused = _waypoint(session, 'climbing_outdoor', 'Bloc')
    _route(session, 'Voie', site, main_waypoint=site)
    first, second = _list(client, SITES)['documents']
    assert first['document_id'] == site.document_id
    assert first['waypoint_type'] == 'climbing_outdoor'
    assert first['uses'] == 1
    assert first['activities'] is None
    assert first['suggestions'][0]['document_id'] == docs.access.document_id
    assert second['document_id'] == unused.document_id

    ends = [docs.access, site]
    _link(session, *(ends if access_is_parent else reversed(ends)))
    assert _ids(client, SITES) == [unused.document_id]
    _post(client, 'dismiss', {'document_id': unused.document_id})
    assert _ids(client, SITES) == []
    assert _ids(client, SITES + '&dismissed=true') == [unused.document_id]


def test_access_of_the_parent_of_the_climbing_site(client, session, docs):
    sector = _waypoint(session, 'climbing_outdoor', 'Secteur')
    # not that of the hut above the site
    _link(session, docs.access, docs.hut)
    _link(session, docs.hut, sector)
    assert _ids(client, SITES) == [sector.document_id]

    site = _waypoint(session, 'climbing_outdoor', 'Site')
    _link(session, site, sector)
    assert set(_ids(client, SITES)) == {site.document_id, sector.document_id}
    _link(session, docs.access, site)
    assert _ids(client, SITES) == []


def test_access_of_a_climbing_site_not_main(client, session, docs):
    site = _waypoint(session, 'climbing_outdoor', 'Site')
    _link(session, docs.access, site)
    route = _route(session, 'Voie', site, docs.summit, main_waypoint=docs.summit)
    assert route.document_id in _ids(client)


@pytest.mark.parametrize('access_is_parent', [True, False])
def test_suggestions_of_the_hut_first(client, session, docs, access_is_parent):
    # farther than the nearest one, and than the limit
    ends = [docs.far_access, docs.hut]
    _link(session, *(ends if access_is_parent else reversed(ends)))
    _link(session, docs.hut, docs.used_route)

    first, second = _list(client)['documents'][0]['suggestions']
    assert first['document_id'] == docs.far_access.document_id
    assert first['distance_km'] > 100
    assert first['access_of'] == {
        'document_id': docs.hut.document_id,
        'title': 'Refuge',
        'waypoint_type': 'hut',
    }
    assert second['document_id'] == docs.access.document_id
    assert second['access_of'] is None

    # the nearest one too: once
    _link(session, docs.access, docs.hut)
    suggestions = _list(client)['documents'][0]['suggestions']
    assert [s['document_id'] for s in suggestions] == [
        docs.access.document_id,
        docs.far_access.document_id,
    ]
    assert all(s['access_of'] for s in suggestions)


def test_suggestions_at_most_six_nearest(client, session, docs):
    near = [
        _waypoint(session, 'access', f'P{dx}', dx) for dx in range(7000, 1000, -1000)
    ]

    suggestions = _list(client)['documents'][0]['suggestions']
    assert [s['document_id'] for s in suggestions] == [
        docs.access.document_id,
        # not the farthest one
        *(access.document_id for access in reversed(near[1:])),
    ]


def test_suggestions_at_most_three_of_the_waypoints(client, session, docs):
    # all farther than the limit of the nearest ones
    far = [_waypoint(session, 'access', f'P{dx}', dx) for dx in (90000, 80000, 70000)]
    for access in (*far, docs.far_access):
        _link(session, access, docs.hut)
    _link(session, docs.hut, docs.used_route)

    suggestions = _list(client)['documents'][0]['suggestions']
    assert [s['document_id'] for s in suggestions] == [
        far[2].document_id,
        far[1].document_id,
        far[0].document_id,
        docs.access.document_id,
    ]
    assert [bool(s['access_of']) for s in suggestions] == [True, True, True, False]


def test_suggestions_not_of_a_linked_route(client, session, docs):
    """The access of another route is not one of the waypoints."""
    other = _route(session, 'Variante', docs.summit)
    _link(session, docs.access, other)
    _link(session, other, docs.used_route)

    (suggestion,) = _list(client)['documents'][0]['suggestions']
    assert suggestion['document_id'] == docs.access.document_id
    assert suggestion['access_of'] is None


def test_suggestions_without_geometry(client, session, docs):
    _link(session, docs.access, docs.hut)
    _link(session, docs.hut, docs.used_route)
    session.delete(docs.used_route.geometry)
    session.flush()

    (suggestion,) = _list(client)['documents'][0]['suggestions']
    assert suggestion['document_id'] == docs.access.document_id
    assert suggestion['distance_km'] is None


def test_routes_left_out(client, session, docs):
    _route(session, 'Slackline', docs.summit, activities=['slacklining'])
    both = _route(session, 'Deux', docs.summit, activities=['slacklining', 'hiking'])
    docs.route.redirects_to = docs.used_route.document_id
    session.flush()

    assert _ids(client) == [docs.used_route.document_id, both.document_id]


def test_huts(client, session, docs):
    _link(session, docs.hut, docs.route)
    (document,) = _list(client, '?kind=huts')['documents']
    assert document['document_id'] == docs.hut.document_id
    assert document['waypoint_type'] == 'hut'
    assert document['uses'] == 1
    assert document['activities'] is None
    assert document['suggestions'][0]['document_id'] == docs.access.document_id


@pytest.mark.parametrize('access_is_parent', [True, False])
def test_huts_with_access(client, session, docs, access_is_parent):
    ends = [docs.access, docs.hut]
    _link(session, *(ends if access_is_parent else reversed(ends)))
    assert _ids(client, '?kind=huts') == []


def test_filters_and_pages(client, session, docs):
    climbing = _route(session, 'Escalade', docs.summit, activities=['rock_climbing'])
    area = _add(
        session,
        Area(area_type='range', locales=[DocumentLocale(lang='fr', title='Massif')]),
    )
    session.add(
        AreaAssociation(document_id=docs.route.document_id, area_id=area.document_id)
    )
    session.flush()

    assert _ids(client, '?activity=rock_climbing') == [climbing.document_id]
    (document,) = _list(client, f'?area={area.document_id}')['documents']
    assert document['document_id'] == docs.route.document_id
    assert [a['title'] for a in document['areas']] == ['Massif']
    page = _list(client, '?offset=1&limit=1')
    assert page['total'] == 3
    assert [d['document_id'] for d in page['documents']] == [climbing.document_id]
    _list(client, '?activity=nope', status=422)
    _list(client, '?kind=nope', status=422)


def test_ranges(client, session, docs):
    def area(area_type, title, *documents):
        added = _add(
            session,
            Area(area_type=area_type, locales=[DocumentLocale(lang='fr', title=title)]),
        )
        for document in documents:
            session.add(
                AreaAssociation(
                    document_id=document.document_id, area_id=added.document_id
                )
            )
        session.flush()
        return added.document_id

    small = area('range', 'Petit', docs.route)
    # the summit is not in the list
    large = area('range', 'Grand', docs.route, docs.used_route, docs.summit)
    huts = area('range', 'Refuges', docs.hut)
    # neither the administrative limits, nor the ranges without any
    area('admin_limits', 'Savoie', docs.route)
    area('range', 'Vide')

    ranges = [
        {'document_id': large, 'title': 'Grand', 'documents': 2},
        {'document_id': small, 'title': 'Petit', 'documents': 1},
    ]
    assert _list(client)['ranges'] == ranges
    # those of the other filters, whatever the area
    body = _list(client, f'?area={small}')
    assert body['total'] == 1
    assert body['ranges'] == ranges
    assert _list(client, '?activity=rock_climbing')['ranges'] == []
    assert _list(client, '?dismissed=true')['ranges'] == []
    assert _list(client, '?kind=huts')['ranges'] == [
        {'document_id': huts, 'title': 'Refuges', 'documents': 1}
    ]
    # on the first page only
    assert _list(client, '?offset=1')['ranges'] is None


def test_dismiss_then_restore(client, session, docs):
    route_id = docs.route.document_id
    _post(client, 'dismiss', {'document_id': route_id, 'reason': 'By boat'})

    assert _ids(client) == [docs.used_route.document_id]
    (document,) = _list(client, '?dismissed=true')['documents']
    assert document['document_id'] == route_id
    assert document['dismissed']['reason'] == 'By boat'
    assert document['dismissed']['by']['forum_username'] == 'moderator'
    assert document['dismissed']['at']

    # told again: the last reason
    _post(client, 'dismiss', {'document_id': route_id})
    (document,) = _list(client, '?dismissed=true')['documents']
    assert document['dismissed']['reason'] is None

    _post(client, 'restore', {'document_id': route_id})
    assert _ids(client, '?dismissed=true') == []
    assert route_id in _ids(client)


def test_dismiss_checks(client, session, docs):
    gym = _waypoint(session, 'climbing_indoor', 'Salle')
    _post(client, 'dismiss', {'document_id': docs.hut.document_id})
    for document_id in (docs.summit.document_id, gym.document_id, 9999999):
        _post(client, 'dismiss', {'document_id': document_id}, status=400)
    _post(client, 'dismiss', {}, status=422)
    _post(
        client,
        'dismiss',
        {'document_id': docs.route.document_id, 'reason': 'x' * 251},
        status=422,
    )


def test_reserved_to_the_moderators(client, docs):
    _list(client, username='contributor', status=403)
    client.get(PREFIX, status=403)
    body = {'document_id': docs.route.document_id}
    for action in ('dismiss', 'restore'):
        _post(client, action, body, username='contributor', status=403)


def test_dismissal_restored_with_the_document(client, session, user_ids, docs):
    route_id = docs.route.document_id
    create_new_version(docs.route, user_ids['contributor'])
    _post(client, 'dismiss', {'document_id': route_id, 'reason': 'By boat'})
    headers = auth_headers(username='moderator')

    client.delete(f'/documents/delete/{route_id}', headers=headers, status=200)
    session.expire_all()
    assert session.get(DismissedMissingAccess, route_id) is None

    (entry,) = client.get('/documents/deleted', headers=headers).json['documents']
    client.post_json(
        f'/documents/deleted/{entry["id"]}/restore', {}, headers=headers, status=200
    )
    assert session.get(DismissedMissingAccess, route_id).reason == 'By boat'


# the position of X, Y
PLACE = 'lon=5.71288995&lat=45.64476396'


def _suggest(client, query, status=200, username='contributor'):
    return client.get(
        f'/documents/access-suggestions?{query}',
        headers=auth_headers(username=username),
        status=status,
    ).json


def test_suggest_from_a_position(client, docs):
    (access,) = _suggest(client, PLACE)['accesses']

    # as for the moderators
    assert [access] == _document(client, docs.route)['suggestions']
    assert access['document_id'] == docs.access.document_id


def test_suggest_nothing_near(client, docs):
    assert _suggest(client, 'lon=-120&lat=-40') == {'accesses': [], 'dismissed': False}


def test_suggest_from_the_tracks_first(client, session, docs):
    for _ in range(2):
        _outing(session, docs.route, track=f'SRID=3857;{_line(150000, 0)}')
    route = f'route={docs.route.document_id}'

    # as for the moderators
    accesses = _suggest(client, f'{PLACE}&{route}')['accesses']
    assert accesses == _document(client, docs.route)['suggestions']
    assert [(a['document_id'], a['outings']) for a in accesses] == [
        (docs.far_access.document_id, 2),
        # near the end of the tracks
        (docs.access.document_id, 2),
    ]

    # already linked
    linked = f'waypoints={docs.far_access.document_id}'
    (access,) = _suggest(client, f'{PLACE}&{linked}&{route}')['accesses']
    assert access['document_id'] == docs.access.document_id

    # another one near the same tracks still tells them
    other = _waypoint(session, 'access', 'Autre', 150500)
    both = f'waypoints={docs.far_access.document_id}'
    far = 'lon=7.06&lat=45.64476396'
    (access,) = _suggest(client, f'{far}&{both}&{route}')['accesses']
    assert (access['document_id'], access['outings'], access['outings_with_track']) == (
        other.document_id,
        2,
        2,
    )

    # not on the map
    summit = f'waypoints={docs.summit.document_id}'
    (access,) = _suggest(client, f'{summit}&{route}')['accesses']
    assert (access['document_id'], access['distance_km']) == (
        docs.far_access.document_id,
        None,
    )

    # not a route given: nothing from the tracks
    for other in ('', f'&route={docs.hut.document_id}', '&route=99999999999'):
        (access,) = _suggest(client, PLACE + other)['accesses']
        assert (access['document_id'], access['outings']) == (
            docs.access.document_id,
            0,
        )


def test_suggest_tells_a_route_needs_no_access(client, docs):
    body = {'document_id': docs.route.document_id}
    route = f'{PLACE}&route={docs.route.document_id}'
    assert _suggest(client, route)['dismissed'] is False

    _post(client, 'dismiss', body)
    dismissed = _suggest(client, route)
    # suggested all the same
    assert dismissed['dismissed'] is True
    assert [a['document_id'] for a in dismissed['accesses']] == [
        docs.access.document_id
    ]
    # not for another route, nor without one
    assert _suggest(client, f'{PLACE}&route=99999999999')['dismissed'] is False
    assert _suggest(client, PLACE)['dismissed'] is False

    _post(client, 'restore', body)
    assert _suggest(client, route)['dismissed'] is False


def test_suggest_not_the_start_of_the_tracks(client, session, docs):
    """No track near an access: nothing tells there is one."""
    assert _suggest(client, PLACE)['accesses'][0]['outings_with_track'] == 0
    _outing(session, docs.route, track=f'SRID=3857;{_line(5000, 6000)}')
    route = f'route={docs.route.document_id}'
    assert _suggest(client, f'{PLACE}&{route}') == _suggest(client, PLACE)


@pytest.mark.parametrize('access_is_parent', [True, False])
def test_suggest_the_accesses_of_the_waypoints_first(
    client, session, docs, access_is_parent
):
    ends = [docs.far_access, docs.hut]
    _link(session, *(ends if access_is_parent else reversed(ends)))
    waypoints = f'waypoints={docs.summit.document_id},{docs.hut.document_id}'

    first, second = _suggest(client, f'{PLACE}&{waypoints}')['accesses']
    assert first['document_id'] == docs.far_access.document_id
    assert first['distance_km'] == pytest.approx(105, abs=1)
    assert first['access_of'] == {
        'document_id': docs.hut.document_id,
        'title': 'Refuge',
        'waypoint_type': 'hut',
    }
    assert second['document_id'] == docs.access.document_id
    assert second['access_of'] is None

    # not on the map yet
    (only,) = _suggest(client, waypoints)['accesses']
    assert only['document_id'] == docs.far_access.document_id
    assert only['distance_km'] is None


def test_suggest_at_most_three_of_the_waypoints(client, session, docs):
    far = [_waypoint(session, 'access', f'P{dx}', dx) for dx in (90000, 80000, 70000)]
    for access in (*far, docs.far_access):
        _link(session, access, docs.hut)

    accesses = _suggest(client, f'{PLACE}&waypoints={docs.hut.document_id}')['accesses']
    assert [a['document_id'] for a in accesses] == [
        far[2].document_id,
        far[1].document_id,
        far[0].document_id,
        docs.access.document_id,
    ]


def test_suggest_not_the_linked_accesses(client, session, docs):
    near = [
        _waypoint(session, 'access', f'P{dx}', dx) for dx in range(2000, 8000, 1000)
    ]
    _link(session, docs.access, docs.hut)
    waypoints = f'waypoints={docs.access.document_id},{docs.hut.document_id}'

    # still six others
    accesses = _suggest(client, f'{PLACE}&{waypoints}')['accesses']
    assert [a['document_id'] for a in accesses] == [a.document_id for a in near]


def test_suggest_not_the_accesses_of_a_route(client, session, docs):
    """The id of a route is none of a waypoint."""
    _link(session, docs.far_access, docs.route)
    suggested = _suggest(client, f'waypoints={docs.route.document_id}')
    assert suggested == {'accesses': [], 'dismissed': False}


def test_suggest_not_a_merged_access(client, session, docs):
    docs.access.redirects_to = docs.far_access.document_id
    session.flush()
    assert _suggest(client, PLACE) == {'accesses': [], 'dismissed': False}


@pytest.mark.parametrize(
    ('query', 'status'),
    [
        ('', 400),
        ('lon=5', 400),
        ('lat=45', 400),
        ('lat=45&waypoints=1', 400),
        # an empty list is none
        ('waypoints=', 400),
        ('lon=5&lat=86', 422),
        ('lon=181&lat=45', 422),
        ('lon=nan&lat=45', 422),
        ('waypoints=1,a', 422),
        ('waypoints=-1', 422),
        ('route=1', 400),
        ('waypoints=1&route=a', 422),
        ('waypoints=2147483648', 422),
        ('waypoints=' + ','.join(['1'] * 101), 422),
    ],
)
def test_suggest_checks(client, query, status):
    _suggest(client, query, status=status)


def test_suggest_reserved_to_the_users(client, docs):
    # before the parameters are checked
    for query in (PLACE, '', 'waypoints=a'):
        client.get(f'/documents/access-suggestions?{query}', status=403)
