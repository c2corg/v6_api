import datetime
from dataclasses import dataclass
from unittest.mock import patch

import pytest
from sqlalchemy import event

from c2corg_api.models import es_sync
from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.article import Article
from c2corg_api.models.association import Association
from c2corg_api.models.document import Document, DocumentGeometry, DocumentLocale
from c2corg_api.models.es_sync import ESDeletedDocument, ESDeletedLocale
from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.user import User
from c2corg_api.models.user_profile import UserProfile
from c2corg_api.models.utils import windowed_query
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.scripts.es.sync import (
    SYNC_OVERLAP,
    create_search_documents,
    get_changed_documents,
    get_changed_documents_for_associations,
    get_changed_outings_oc,
    get_changed_routes_and_outings_wr,
    get_changed_routes_ro,
    get_changed_users,
    get_deleted_locale_documents,
    get_documents,
    get_documents_per_type,
    get_outing_counts,
    popularity,
    sync_deleted_documents,
    sync_documents,
    sync_es,
    to_search_documents,
)
from c2corg_api.search import sync_status
from c2corg_api.tests import global_userids
from c2corg_api.views.document import create_new_version


@dataclass
class Docs:
    """The documents of the tests, built by `docs`."""

    waypoint1: Waypoint
    waypoint2: Waypoint
    route1: Route
    waypoint3: Waypoint
    outing1: Outing


@pytest.fixture(autouse=True)
def docs(session, user_ids) -> Docs:
    _, date_now = es_sync.get_status(session)
    sync_status.set_last_update(date_now)

    waypoint1 = Waypoint(
        document_id=71171,
        waypoint_type='summit',
        elevation=2000,
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
        locales=[
            WaypointLocale(
                lang='fr',
                title='Mont Granier',
                description='...',
                summary='Le Mont [b]Granier[/b]',
            ),
            WaypointLocale(
                lang='en',
                title='Mont Granier',
                description='...',
                summary='The Mont Granier',
            ),
        ],
    )
    waypoint2 = Waypoint(
        document_id=71172,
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
    route1 = Route(
        document_id=71173,
        activities=['skitouring'],
        elevation_max=1500,
        elevation_min=700,
        height_diff_up=800,
        height_diff_down=800,
        durations='1',
        locales=[
            RouteLocale(
                lang='en',
                title='Face N',
                description='...',
                gear='paraglider',
                title_prefix='Mont Blanc',
            )
        ],
    )
    waypoint3 = Waypoint(
        document_id=71174,
        redirects_to=71171,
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
    outing1 = Outing(
        activities=['skitouring'],
        date_start=datetime.date(2016, 1, 1),
        date_end=datetime.date(2016, 1, 1),
        locales=[
            OutingLocale(lang='en', title='...', description='...', weather='sunny')
        ],
    )
    session.add_all([waypoint1, waypoint2, waypoint3, route1, outing1])
    session.flush()

    user_id = user_ids['contributor']
    create_new_version(waypoint1, user_id)
    create_new_version(waypoint2, user_id)
    create_new_version(waypoint3, user_id)
    create_new_version(route1, user_id)
    create_new_version(outing1, user_id)

    association_wr = Association.create(waypoint1, route1)
    association_ww = Association.create(waypoint2, waypoint1)
    association_ro = Association.create(route1, outing1)
    user = session.get(UserProfile, user_ids['contributor'])
    association_uo = Association.create(user, outing1)
    session.add_all(
        [
            association_wr,
            association_ww,
            association_ro,
            association_uo,
            association_wr.get_log(user_id),
            association_ww.get_log(user_id),
            association_ro.get_log(user_id),
            association_uo.get_log(user_id),
        ]
    )
    session.flush()
    return Docs(
        waypoint1=waypoint1,
        waypoint2=waypoint2,
        route1=route1,
        waypoint3=waypoint3,
        outing1=outing1,
    )


def test_get_changed_documents(session):
    last_update = sync_status.get_last_update()

    changed_documents = get_changed_documents(session, last_update)
    assert len(changed_documents) == 5
    assert 'o' == changed_documents[0][1]
    assert 'r' == changed_documents[1][1]
    assert 'w' == changed_documents[2][1]

    assert (
        len(get_changed_documents(session, last_update + datetime.timedelta(0, 1))) == 0
    )


def test_get_changed_documents_for_associations(session, docs):
    last_update = sync_status.get_last_update()

    changed_documents = get_changed_documents_for_associations(session, last_update)
    # W1 -> R1 and W2 -> W1 give R1 and O1 each, R1 -> O1 and U -> O1 give O1, and
    # R1 -> O1 gives R1 (its popularity counts its outings)
    assert sorted(changed_documents) == sorted(
        [
            (docs.route1.document_id, 'r'),
            (docs.outing1.document_id, 'o'),
            (docs.route1.document_id, 'r'),
            (docs.outing1.document_id, 'o'),
            (docs.outing1.document_id, 'o'),
            (docs.route1.document_id, 'r'),
        ]
    )

    assert (
        len(
            get_changed_documents_for_associations(
                session, last_update + datetime.timedelta(0, 1)
            )
        )
        == 0
    )


def test_get_changed_routes_and_outings_wr(session, docs):
    last_update = sync_status.get_last_update()

    # the outings of R1 list the waypoints of R1, so they have to be
    # updated too when W1 -> R1 changes
    changed_documents = get_changed_routes_and_outings_wr(session, last_update)
    assert sorted(changed_documents) == sorted(
        [
            (docs.route1.document_id, 'r'),
            (docs.outing1.document_id, 'o'),
        ]
    )

    assert (
        get_changed_routes_and_outings_wr(
            session, last_update + datetime.timedelta(0, 1)
        )
        == []
    )


def test_get_changed_users(session, user_ids):
    user_id = user_ids['contributor']
    user = session.get(User, user_id)
    user.name = 'changed'
    session.flush()

    last_update = sync_status.get_last_update()

    changed_users = get_changed_users(session, last_update)
    assert len(changed_users) == 1
    assert user_id == changed_users[0][0]
    assert 'u' == changed_users[0][1]

    assert (
        len(get_changed_documents(session, last_update + datetime.timedelta(0, 1))) == 0
    )


def test_get_deleted_locale_documents(session, docs):
    # simulate removing a locale
    session.add(
        ESDeletedLocale(document_id=docs.waypoint1.document_id, type='w', lang='fr')
    )
    session.flush()

    last_update = sync_status.get_last_update()

    changed_documents = get_deleted_locale_documents(session, last_update)

    assert len(changed_documents) == 1
    assert 'w' == changed_documents[0][1]


def test_get_documents_reads_only_the_given_ids(db_connection, session, docs):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    # a chunk size of 1: one query per document
    ids = {docs.waypoint2.document_id, docs.waypoint1.document_id}
    event.listen(db_connection, 'before_cursor_execute', record)
    try:
        found = list(get_documents(session, 'w', 1, ids))
    finally:
        event.remove(db_connection, 'before_cursor_execute', record)

    # no window over the whole documents table, as for fill_index
    assert not [s for s in statements if 'row_number' in s]
    assert [doc.document_id for doc in found] == sorted(ids)


def test_get_documents_all(session, docs):
    found = list(get_documents(session, 'w', 1, ignore_redirects=True))

    found_ids = [doc.document_id for doc in found]
    assert docs.waypoint1.document_id in found_ids
    assert docs.waypoint2.document_id in found_ids
    assert docs.waypoint3.document_id not in found_ids


def test_get_documents_all_windows_cover_only_the_type(db_connection, session, docs):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db_connection, 'before_cursor_execute', record)
    try:
        found = list(get_documents(session, 'w', 1, ignore_redirects=True))
    finally:
        event.remove(db_connection, 'before_cursor_execute', record)

    # one window per waypoint (not redirected) rather than per document
    waypoints = [
        s for s in statements if s.startswith('SELECT guidebook.waypoints.document_id')
    ]
    assert len(waypoints) == len(found)
    windows = [s for s in statements if 'row_number' in s]
    assert len(windows) == 1
    assert 'guidebook.documents.type' in windows[0]
    assert 'redirects_to IS NULL' in windows[0]


def test_windows_cover_the_rows_below_the_first_one(session, docs):
    # a document that starts matching `where` while the windows are read (its
    # redirection removed) must not fall below the first window
    ids = sorted(
        doc.document_id for doc in (docs.waypoint1, docs.waypoint2, docs.waypoint3)
    )
    where = [Document.type == 'w', Document.document_id != ids[0]]
    query = session.query(Waypoint).filter(Waypoint.document_id.in_(ids))
    found = [
        doc.document_id for doc in windowed_query(query, Document.document_id, 1, where)
    ]
    assert found == ids


def test_get_documents_per_type():
    changed_documents = [(1, 'r'), (2, 'w'), (3, 'r'), (4, 'r'), (4, 'r')]
    docs_per_type = get_documents_per_type(changed_documents)
    assert docs_per_type == {'r': {1, 3, 4}, 'w': {2}}


def test_create_search_documents(session, docs):
    search_documents = []
    batch_mock = _create_mock_match(search_documents)(None, 1000)

    docs.route1.geometry = DocumentGeometry()
    docs.route1.geometry.lon_lat = '{"type": "Point", "coordinates": [6, 46]}'
    create_search_documents(session, 'r', [docs.route1], batch_mock)
    doc = search_documents[0]

    assert doc['_op_type'] == 'index'
    assert doc['_id'] == docs.route1.document_id
    assert doc['title_en'] == 'Mont Blanc : Face N'
    # self.assertEqual(doc['description_en'], '...')
    assert doc['geom'] == [6, 46]


def test_create_search_documents_user_profile(session):
    search_documents = []
    batch_mock = _create_mock_match(search_documents)(None, 1000)

    document_id = global_userids['contributor']
    user_profile = session.get(UserProfile, document_id)

    create_search_documents(session, 'u', [user_profile], batch_mock)
    doc = search_documents[0]

    assert doc['_op_type'] == 'index'
    assert doc['_id'] == document_id
    assert doc['title_en'] == 'Contributor contributor'
    # self.assertEqual(doc['description_en'], 'Me')
    assert doc['title_fr'] == 'Contributor contributor'
    # self.assertEqual(doc['description_fr'], 'Moi')


@patch('c2corg_api.scripts.es.sync.ElasticBatch')
def test_sync_documents(mock, session, user_ids, docs):
    search_documents = []
    mock.side_effect = _create_mock_match(search_documents)

    # test that unconfirmed users are ignored
    user_id = user_ids['contributor2']
    user = session.get(User, user_id)
    user.email_validated = False
    session.flush()

    changed_documents = [
        (docs.waypoint1.document_id, 'w'),
        (docs.waypoint2.document_id, 'w'),
        (docs.waypoint3.document_id, 'w'),
        (docs.route1.document_id, 'r'),
        (docs.outing1.document_id, 'o'),
        (user_id, 'u'),
    ]
    sync_documents(session, changed_documents, 1000)
    assert len(search_documents) == 5

    redirected_doc = _get_by_id(search_documents, docs.waypoint3.document_id)
    assert redirected_doc['_op_type'] == 'delete'

    waypoint1_doc = _get_by_id(search_documents, docs.waypoint1.document_id)
    assert waypoint1_doc['geom'][0] == pytest.approx(5.71288995, abs=5e-8)
    assert waypoint1_doc['geom'][1] == pytest.approx(45.64476395, abs=5e-8)

    route_doc = _get_by_id(search_documents, docs.route1.document_id)
    assert route_doc['title_en'] == 'Mont Blanc : Face N'
    assert set(route_doc['waypoints']) == {
        docs.waypoint1.document_id,
        docs.waypoint2.document_id,
    }

    outing_doc = _get_by_id(search_documents, docs.outing1.document_id)
    assert outing_doc['title_en'] == '...'
    assert set(outing_doc['waypoints']) == {
        docs.waypoint1.document_id,
        docs.waypoint2.document_id,
    }


@patch('c2corg_api.scripts.es.sync.ElasticBatch')
def test_sync_deleted_documents(mock, session, docs):
    search_documents = []
    mock.side_effect = _create_mock_match(search_documents)

    deleted_documents = [
        (docs.waypoint1.document_id, 'w'),
        (docs.route1.document_id, 'r'),
        (docs.outing1.document_id, 'o'),
    ]
    sync_deleted_documents(session, deleted_documents, 1000)
    assert len(search_documents) == 3

    waypoint1_doc = _get_by_id(search_documents, docs.waypoint1.document_id)
    assert waypoint1_doc['_op_type'] == 'delete'

    route_doc = _get_by_id(search_documents, docs.route1.document_id)
    assert route_doc['_op_type'] == 'delete'

    outing_doc = _get_by_id(search_documents, docs.outing1.document_id)
    assert outing_doc['_op_type'] == 'delete'


@pytest.mark.parametrize(
    ('age', 'synced'),
    [
        (datetime.timedelta(minutes=1), True),
        (SYNC_OVERLAP + datetime.timedelta(minutes=1), False),
    ],
)
@patch('c2corg_api.scripts.es.sync.ElasticBatch')
def test_sync_es_reads_late_commits(mock, session, docs, age, synced):
    """Sync a change committed after the last sync with an older timestamp."""
    # a deletion whose transaction started before the last sync and committed
    # after it: its `deleted_at` is older than `last_update`
    search_documents = []
    mock.side_effect = _create_mock_match(search_documents)
    last_update = sync_status.get_last_update()
    session.add(
        ESDeletedDocument(document_id=987654, type='w', deleted_at=last_update - age)
    )
    session.flush()

    sync_es(session)

    deleted = _get_by_id(search_documents, 987654)
    assert (deleted is not None and deleted['_op_type'] == 'delete') is synced


def _get_by_id(search_documents, document_id):
    return next(filter(lambda doc: doc['_id'] == document_id, search_documents), None)


def _create_mock_match(actions):
    class MockBatch:
        def __init__(self, client, batch_size):
            pass

        def add(self, action):
            actions.append(action)

        def __enter__(self):
            pass

        def __exit__(self, exc_type, exc_val, exc_tb):
            pass

    return MockBatch


def test_get_changed_outings_oc(session, user_ids, docs):
    last_update = sync_status.get_last_update()
    article = Article(categories=['site_info'], article_type='collab')
    session.add(article)
    session.flush()
    association = Association.create(docs.outing1, article)
    session.add_all([association, association.get_log(user_ids['contributor'])])
    session.flush()

    # O1 lists the ids of its articles, it has to be updated
    assert get_changed_outings_oc(session, last_update) == [
        (docs.outing1.document_id, 'o')
    ]
    assert get_changed_outings_oc(session, last_update + datetime.timedelta(0, 1)) == []


def test_create_search_documents_outing_articles(session, docs):
    article = Article(categories=['site_info'], article_type='collab')
    session.add(article)
    session.flush()
    session.add(Association.create(docs.outing1, article))
    session.flush()
    session.expire(docs.outing1)

    search_documents = []
    batch_mock = _create_mock_match(search_documents)(None, 1000)
    create_search_documents(session, 'o', [docs.outing1], batch_mock)

    assert search_documents[0]['articles'] == [article.document_id]


# the popularity: the outings of the routes and the waypoints


def _add_outings(session, user_ids, route, count):
    outings = [
        Outing(
            activities=['hiking'],
            date_start=datetime.date(2016, 1, 1),
            date_end=datetime.date(2016, 1, 1),
            locales=[OutingLocale(lang='fr', title='Sortie')],
        )
        for _ in range(count)
    ]
    session.add_all(outings)
    session.flush()
    associations = [Association.create(route, outing) for outing in outings]
    session.add_all(associations)
    session.flush()
    return outings


@pytest.mark.parametrize(
    ('outings', 'expected'),
    [(0, 1), (9, 1.02), (99, 1.04), (999, 1.05), (9999, 1.05), (10**7, 1.05)],
)
def test_popularity(outings, expected):
    assert popularity(outings) == pytest.approx(expected)


def test_outing_counts(session, user_ids, docs):
    # the outing of the fixture, and two more ones for the route
    _add_outings(session, user_ids, docs.route1, 2)

    assert get_outing_counts(session, 'r', [docs.route1.document_id]) == {
        docs.route1.document_id: 3
    }
    # the waypoint of the route, not its parent, nor the others
    waypoint_ids = [docs.waypoint1.document_id, docs.waypoint2.document_id]
    assert get_outing_counts(session, 'w', waypoint_ids) == {
        docs.waypoint1.document_id: 3
    }
    assert get_outing_counts(session, 'o', [docs.outing1.document_id]) == {}
    assert get_outing_counts(session, 'r', []) == {}


def test_outings_of_two_routes_of_a_waypoint_are_counted_once(session, user_ids, docs):
    other_route = Route(
        activities=['hiking'],
        locales=[RouteLocale(lang='fr', title='Autre', title_prefix='Mont Granier')],
    )
    session.add(other_route)
    session.flush()
    session.add(Association.create(docs.waypoint1, other_route))
    # the outing of the fixture is also an outing of the second route
    session.add(Association.create(other_route, docs.outing1))
    session.flush()

    assert get_outing_counts(session, 'w', [docs.waypoint1.document_id]) == {
        docs.waypoint1.document_id: 1
    }


def test_create_search_documents_popularity(session, user_ids, docs):
    _add_outings(session, user_ids, docs.route1, 8)
    search_documents = []
    batch_mock = _create_mock_match(search_documents)(None, 1000)

    create_search_documents(session, 'r', [docs.route1], batch_mock)
    create_search_documents(session, 'w', [docs.waypoint1, docs.waypoint3], batch_mock)
    create_search_documents(session, 'o', [docs.outing1], batch_mock)

    route, waypoint, redirect, outing = search_documents
    # 9 outings
    assert route['popularity'] == pytest.approx(1.02)
    assert waypoint['popularity'] == pytest.approx(1.02)
    # a redirection is deleted from the index, the outings have none
    assert redirect['_op_type'] == 'delete'
    assert 'popularity' not in redirect
    assert 'popularity' not in outing


def test_popularity_is_counted_by_batch_of_documents(session, docs):
    documents = [docs.waypoint1, docs.waypoint2] * 3

    with patch(
        'c2corg_api.scripts.es.sync.get_outing_counts', return_value={}
    ) as counts:
        list(to_search_documents(session, 'w', documents, 'index', batch_size=4))

    # 6 documents in batches of 4: two queries, not six
    assert counts.call_count == 2
    assert [len(call.args[2]) for call in counts.call_args_list] == [4, 2]


def test_get_changed_routes_ro(session, user_ids, docs):
    last_update = sync_status.get_last_update()

    # the association of the fixture: the route has a new outing
    assert get_changed_routes_ro(session, last_update) == [
        (docs.route1.document_id, 'r')
    ]
    assert get_changed_routes_ro(session, last_update + datetime.timedelta(0, 1)) == []
    # the route is part of the changed documents of the associations
    changed = get_changed_documents_for_associations(session, last_update)
    assert (docs.route1.document_id, 'r') in changed


# what the documents are about: the titles of their areas, loaded by batch


def _area(title_fr, title_en):
    return Area(
        area_type='range',
        locales=[
            DocumentLocale(lang='fr', title=title_fr),
            DocumentLocale(lang='en', title=title_en),
        ],
    )


def test_create_search_documents_context(session, docs):
    vanoise, savoie = _area('Vanoise', 'Vanoise'), _area('Savoie', 'Savoy')
    session.add_all([vanoise, savoie])
    session.flush()
    session.add_all(
        AreaAssociation(document_id=docs.route1.document_id, area_id=area.document_id)
        for area in (vanoise, savoie)
    )
    session.flush()
    session.expire_all()

    search_documents = []
    batch_mock = _create_mock_match(search_documents)(None, 1000)
    route = get_documents(session, 'r', 1000, {docs.route1.document_id})
    create_search_documents(session, 'r', route, batch_mock)

    doc = search_documents[0]
    assert set(doc['context'].split()) == {'Vanoise', 'Savoie', 'Savoy'}
    assert 'ski' in doc['context_kind'].split()
    assert set(doc['areas']) == {vanoise.document_id, savoie.document_id}


def test_area_titles_are_not_loaded_one_document_at_a_time(session, docs):
    areas = [_area('Vanoise', 'Vanoise'), _area('Savoie', 'Savoy')]
    session.add_all(areas)
    session.flush()
    waypoints = [docs.waypoint1, docs.waypoint2]
    session.add_all(
        AreaAssociation(document_id=waypoint.document_id, area_id=area.document_id)
        for waypoint in waypoints
        for area in areas
    )
    session.flush()

    def statements(ids):
        session.expire_all()
        queries = []

        def count(conn, cursor, statement, *args):
            queries.append(statement)

        event.listen(session.get_bind(), 'before_cursor_execute', count)
        try:
            for document in get_documents(session, 'w', 1000, ids):
                _ = [
                    locale.title for area in document._areas for locale in area.locales
                ]
        finally:
            event.remove(session.get_bind(), 'before_cursor_execute', count)
        return len(queries)

    one = statements({docs.waypoint1.document_id})
    two = statements({docs.waypoint1.document_id, docs.waypoint2.document_id})
    assert one == two
