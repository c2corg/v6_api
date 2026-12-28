import os
from dataclasses import dataclass
from unittest import mock

import pytest
import requests
from httmock import HTTMock, all_requests
from sqlalchemy.sql.expression import or_

from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.models.association import Association, AssociationLog
from c2corg_api.models.document import DocumentGeometry, DocumentLocale, UpdateType
from c2corg_api.models.document_history import DocumentVersion
from c2corg_api.models.favourite import Favourite, FavouriteLog
from c2corg_api.models.feed import DocumentChange, update_feed_document_create
from c2corg_api.models.image import Image
from c2corg_api.models.route import ROUTE_TYPE, Route, RouteLocale
from c2corg_api.models.stoparea import Stoparea
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.tests import auth_headers, send_json
from c2corg_api.tests.views import scenarios
from c2corg_api.views.document import create_new_version, update_version

PREFIX = '/documents/merge'


@dataclass
class Docs:
    """The documents of the tests, built by `docs`."""

    waypoint1: Waypoint
    waypoint2: Waypoint
    waypoint3: Waypoint
    waypoint4: Waypoint
    route1: Route
    route2: Route
    image1: Image
    image2: Image


@pytest.fixture(autouse=True)
def docs(session, user_ids) -> Docs:
    contributor_id = user_ids['contributor']

    waypoint1 = Waypoint(
        waypoint_type='summit',
        elevation=2000,
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
        locales=[
            WaypointLocale(
                lang='fr',
                title='Dent de Crolles',
                description='...',
                summary='La Dent de Crolles',
            )
        ],
    )
    session.add(waypoint1)
    waypoint2 = Waypoint(
        waypoint_type='summit',
        elevation=4985,
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
        locales=[
            WaypointLocale(
                lang='en',
                title='Mont Blanc',
                description='...',
                summary='The heighest point in Europe',
            )
        ],
    )
    session.add(waypoint2)
    session.flush()
    waypoint3 = Waypoint(
        waypoint_type='summit',
        elevation=4985,
        redirects_to=waypoint1.document_id,
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
        locales=[
            WaypointLocale(
                lang='en',
                title='Mont Blanc',
                description='...',
                summary='The heighest point in Europe',
            )
        ],
    )
    session.add(waypoint3)
    waypoint4 = Waypoint(
        waypoint_type='summit',
        elevation=4985,
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
        locales=[
            WaypointLocale(
                lang='en',
                title='Mont Blanc',
                description='...',
                summary='The heighest point in Europe',
            )
        ],
    )
    session.add(waypoint4)
    session.flush()

    route1 = Route(
        activities=['skitouring'],
        elevation_max=1500,
        elevation_min=700,
        main_waypoint_id=waypoint1.document_id,
        locales=[
            RouteLocale(
                lang='fr',
                title='Mont Blanc du ciel',
                description='...',
                summary='Ski',
            )
        ],
    )
    session.add(route1)

    route2 = Route(
        activities=['skitouring'],
        elevation_max=1400,
        elevation_min=700,
        main_waypoint_id=waypoint1.document_id,
        locales=[
            RouteLocale(
                lang='fr',
                title='Mont Blanc du soleil',
                description='...',
                summary='Ski',
            )
        ],
    )
    session.add(route2)
    session.flush()

    create_new_version(waypoint1, contributor_id)
    update_feed_document_create(waypoint1, contributor_id)

    create_new_version(route1, contributor_id)
    update_feed_document_create(route1, contributor_id)

    create_new_version(route2, contributor_id)
    update_feed_document_create(route2, contributor_id)

    association = Association.create(parent_document=waypoint1, child_document=route1)
    session.add(association)
    session.add(association.get_log(user_ids['contributor']))

    association = Association.create(parent_document=waypoint1, child_document=route2)
    session.add(association)
    session.add(association.get_log(user_ids['contributor']))

    association = Association.create(
        parent_document=waypoint1, child_document=waypoint4
    )
    session.add(association)
    session.add(association.get_log(user_ids['contributor']))

    association = Association.create(
        parent_document=waypoint2, child_document=waypoint4
    )
    session.add(association)
    session.add(association.get_log(user_ids['contributor']))
    session.flush()

    image1 = Image(
        filename='image1.jpg',
        activities=['paragliding'],
        height=1500,
        image_type='collaborative',
        locales=[
            DocumentLocale(
                lang='en', title='Mont Blanc from the air', description='...'
            )
        ],
    )
    session.add(image1)

    image2 = Image(
        filename='image2.jpg',
        activities=['paragliding'],
        height=1500,
        image_type='collaborative',
        locales=[
            DocumentLocale(
                lang='en', title='Mont Blanc from the air', description='...'
            )
        ],
    )
    session.add(image2)

    session.flush()
    create_new_version(image1, contributor_id)
    session.flush()

    image1.filename = 'image1.1.jpg'
    session.flush()
    update_version(image1, contributor_id, 'changed filename', [UpdateType.FIGURES], [])
    session.flush()

    session.add(
        Favourite(
            document_id=route1.document_id,
            document_type=ROUTE_TYPE,
            user_id=contributor_id,
        )
    )
    session.add(
        FavouriteLog(
            document_id=route1.document_id,
            document_type=ROUTE_TYPE,
            user_id=contributor_id,
            is_creation=True,
        )
    )
    session.flush()
    return Docs(
        waypoint1=waypoint1,
        waypoint2=waypoint2,
        waypoint3=waypoint3,
        waypoint4=waypoint4,
        route1=route1,
        route2=route2,
        image1=image1,
        image2=image2,
    )


def _post(client, body, expected_status):
    headers = auth_headers(username='moderator')
    return send_json(
        client, 'post', PREFIX, body, headers=headers, status=expected_status
    )


def test_non_unauthorized(client):
    send_json(client, 'post', PREFIX, {}, status=403)

    headers = auth_headers(username='contributor')
    send_json(client, 'post', PREFIX, {}, headers=headers, status=403)


def test_empty_body(client):
    _post(client, {}, 422)


def test_same_document(client, docs):
    _post(
        client,
        {
            'source_document_id': docs.waypoint1.document_id,
            'target_document_id': docs.waypoint1.document_id,
        },
        400,
    )


def test_non_existing_documents(client):
    _post(
        client,
        {'source_document_id': -9999999, 'target_document_id': -99999999},
        400,
    )


def test_not_same_types(client, docs):
    _post(
        client,
        {
            'source_document_id': docs.waypoint1.document_id,
            'target_document_id': docs.route1.document_id,
        },
        400,
    )


def test_already_merged(client, docs):
    _post(
        client,
        {
            'source_document_id': docs.waypoint3.document_id,
            'target_document_id': docs.waypoint2.document_id,
        },
        400,
    )
    _post(
        client,
        {
            'source_document_id': docs.waypoint2.document_id,
            'target_document_id': docs.waypoint3.document_id,
        },
        400,
    )


def test_merge_waypoint(client, session, docs):
    _post(
        client,
        {
            'source_document_id': docs.waypoint1.document_id,
            'target_document_id': docs.waypoint2.document_id,
        },
        200,
    )

    # check that associations have been transferred
    association_count = (
        session.query(Association)
        .filter(
            or_(
                Association.parent_document_id == docs.waypoint1.document_id,
                Association.child_document_id == docs.waypoint1.document_id,
            )
        )
        .count()
    )
    assert 0 == association_count
    association_log_count = (
        session.query(AssociationLog)
        .filter(
            or_(
                AssociationLog.parent_document_id == docs.waypoint1.document_id,
                AssociationLog.child_document_id == docs.waypoint1.document_id,
            )
        )
        .count()
    )
    assert 0 == association_count
    assert 0 == association_log_count

    association_route = session.get(
        Association, (docs.waypoint2.document_id, docs.route1.document_id)
    )
    assert association_route is not None

    # check that main waypoints are transferred
    session.refresh(docs.route1)
    assert docs.route1.main_waypoint_id == docs.waypoint2.document_id
    route_locale = docs.route1.locales[0]
    assert 'Mont Blanc' == route_locale.title_prefix

    # check that the redirection is set
    session.refresh(docs.waypoint1)
    assert docs.waypoint1.redirects_to == docs.waypoint2.document_id
    # merged into waypoint1 before: one level of redirection only
    session.refresh(docs.waypoint3)
    assert docs.waypoint3.redirects_to == docs.waypoint2.document_id

    # check that a new version was created for the source document
    new_source_version = (
        session.query(DocumentVersion)
        .filter(DocumentVersion.document_id == docs.waypoint1.document_id)
        .order_by(DocumentVersion.id.desc())
        .first()
    )
    assert new_source_version is not None
    assert (
        f'merged with {docs.waypoint2.document_id}'
        == new_source_version.history_metadata.comment
    )

    # check that the cache versions are updated
    scenarios.check_cache_version(session, docs.waypoint1.document_id, 2)
    scenarios.check_cache_version(session, docs.waypoint2.document_id, 3)
    scenarios.check_cache_version(session, docs.route1.document_id, 2)

    # check that the feed entry is removed
    feed_count = (
        session.query(DocumentChange)
        .filter(DocumentChange.document_id == docs.waypoint1.document_id)
        .count()
    )
    assert 0 == feed_count


def test_merge_image(client, settings, docs):
    call = {'times': 0}

    @all_requests
    def image_service_mock(url, request):
        call['times'] += 1
        call['request.body'] = request.body.split('&')
        call['request.url'] = request.url
        return {'status_code': 200, 'content': ''}

    with HTTMock(image_service_mock):
        _post(
            client,
            {
                'source_document_id': docs.image1.document_id,
                'target_document_id': docs.image2.document_id,
            },
            200,
        )
        assert call['times'] == 1
        assert 'filenames=image1.1.jpg' in call['request.body']
        assert 'filenames=image1.jpg' in call['request.body']
        assert call['request.url'] == settings['image_backend.url'] + '/delete'


def test_merge_image_error_deleting_files(client, settings, docs):
    """Test that the merge request is also successful if the image files
    cannot be deleted.
    """
    call = {'times': 0}

    @all_requests
    def image_service_mock(url, request):
        call['times'] += 1
        call['request.body'] = request.body.split('&')
        call['request.url'] = request.url
        return {'status_code': 500, 'content': 'some random error'}

    with HTTMock(image_service_mock):
        _post(
            client,
            {
                'source_document_id': docs.image1.document_id,
                'target_document_id': docs.image2.document_id,
            },
            200,
        )
        assert call['times'] == 1
        assert 'filenames=image1.1.jpg' in call['request.body']
        assert 'filenames=image1.jpg' in call['request.body']
        assert call['request.url'] == settings['image_backend.url'] + '/delete'


def test_tags(client, session, docs):
    _post(
        client,
        {
            'source_document_id': docs.route1.document_id,
            'target_document_id': docs.route2.document_id,
        },
        200,
    )

    # Check tags and logs have been transfered from route1 to route2
    count = (
        session.query(Favourite)
        .filter(Favourite.document_id == docs.route2.document_id)
        .count()
    )
    assert count == 1
    count = (
        session.query(FavouriteLog)
        .filter(FavouriteLog.document_id == docs.route2.document_id)
        .count()
    )
    assert count == 1


NAVITIA_ENV = {
    'NAVITIA_API_KEY': 'key',  # 'test-key' disables the search
    'MAX_DISTANCE_WAYPOINT_TO_STOPAREA': '5000',
    'WALKING_SPEED': '1.12',
    'MAX_STOP_AREA_FOR_1_WAYPOINT': '5',
}


def _navitia(lon='5.71'):
    """Answer the calls of the search: one stop area, with one line."""

    def get(url, **kwargs):
        if url.endswith('/places_nearby'):
            stop = {
                'id': 'stop:near-target',
                'name': 'Near the target',
                'embedded_type': 'stop_area',
                'stop_area': {'coord': {'lon': lon, 'lat': '45.61'}},
            }
            answer = {'places_nearby': [stop]}
        elif url.endswith('/journeys'):
            answer = {'journeys': [{'duration': 600}]}
        else:
            line = {'code': '1', 'name': 'Line 1', 'network': {'name': 'Network'}}
            answer = {'places': [{'stop_area': {'lines': [line]}}]}
        return mock.Mock(json=lambda: answer)

    return get


def _merge_accesses(
    client,
    session,
    docs,
    navitia,
    types=('access', 'access'),
    source_has_stops=True,
    target_has_stops=False,
):
    """Merge waypoint1 into waypoint2; return the URLs called at Navitia."""
    docs.waypoint1.waypoint_type, docs.waypoint2.waypoint_type = types
    # away from the source
    docs.waypoint2.geometry.geom = 'SRID=3857;POINT(640000 5730000)'
    stop = Stoparea(
        navitia_id='stop:known', stoparea_name='Known', line='Bus 1', operator='Network'
    )
    session.add(stop)
    session.flush()
    for waypoint, has_stops in (
        (docs.waypoint1, source_has_stops),
        (docs.waypoint2, target_has_stops),
    ):
        if has_stops:
            session.add(
                WaypointStoparea(
                    stoparea_id=stop.stoparea_id,
                    waypoint_id=waypoint.document_id,
                    distance=3,
                )
            )
    session.flush()
    with (
        mock.patch.dict(os.environ, NAVITIA_ENV),
        mock.patch('requests.get', side_effect=navitia) as get,
    ):
        _post(
            client,
            {
                'source_document_id': docs.waypoint1.document_id,
                'target_document_id': docs.waypoint2.document_id,
            },
            200,
        )
    # merged, whatever Navitia answered
    session.refresh(docs.waypoint1)
    assert docs.waypoint1.redirects_to == docs.waypoint2.document_id
    assert session.get(
        Association, (docs.waypoint2.document_id, docs.route1.document_id)
    )
    # the stops of the source are left, for an unmerge
    assert _stops(session, docs.waypoint1) == (
        [('stop:known', 3)] if source_has_stops else []
    )
    return [call.args[0] for call in get.call_args_list]


def _stops(session, waypoint):
    return [
        tuple(row)
        for row in session.query(Stoparea.navitia_id, WaypointStoparea.distance)
        .join(WaypointStoparea, WaypointStoparea.stoparea_id == Stoparea.stoparea_id)
        .filter(WaypointStoparea.waypoint_id == waypoint.document_id)
    ]


def test_merge_access_searches_the_missing_stops(client, session, docs):
    urls = _merge_accesses(client, session, docs, _navitia())

    assert len(urls) == 3
    # around the target, not the source
    lon_lat = urls[0].removesuffix('/places_nearby').rsplit('/', 1)[1]
    assert [float(value) for value in lon_lat.split(';')] == pytest.approx(
        [5.7492, 45.6849], abs=1e-3
    )
    assert _stops(session, docs.waypoint2) == [('stop:near-target', 0.67)]


@pytest.mark.parametrize(
    'case',
    [
        {'types': ('summit', 'summit')},
        {'types': ('access', 'summit')},
        {'source_has_stops': False},
        {'target_has_stops': True},
    ],
)
def test_merge_makes_no_useless_navitia_call(client, session, docs, case):
    assert _merge_accesses(client, session, docs, _navitia(), **case) == []
    assert _stops(session, docs.waypoint2) == (
        [('stop:known', 3)] if case.get('target_has_stops') else []
    )


@pytest.mark.parametrize(
    'navitia',
    [
        requests.exceptions.Timeout(),
        requests.exceptions.ConnectionError(),
        HTTPServiceUnavailable('navitia_budget_exceeded'),
        # not JSON
        lambda url, **kwargs: mock.Mock(json=mock.Mock(side_effect=ValueError)),
        lambda url, **kwargs: mock.Mock(json=lambda: {'error': {'id': 'x'}}),
        # not of the expected shape
        lambda url, **kwargs: mock.Mock(json=lambda: {'places_nearby': ['x']}),
        # refused by PostgreSQL: the transaction must stay usable
        _navitia(lon='east'),
    ],
)
def test_merge_access_navitia_failure(client, session, docs, navitia):
    assert _merge_accesses(client, session, docs, navitia)
    assert _stops(session, docs.waypoint2) == []
