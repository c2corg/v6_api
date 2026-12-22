"""The views counter of the outings: who sees it, who changes its setting."""

import importlib.util
import os
from datetime import date
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from c2corg_api.models.association import Association
from c2corg_api.models.document import Document, DocumentGeometry
from c2corg_api.models.document_history import DocumentVersion
from c2corg_api.models.outing import OUTING_TYPE, ArchiveOuting, Outing, OutingLocale
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.tests import alembic_scripts_folder, auth_headers, send_json
from c2corg_api.tests.views import scenarios
from c2corg_api.views import add_vary
from c2corg_api.views.document import create_new_version

FIREFOX = 'Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0'

# the readers: anonymous, not associated to the outing, associated, moderator
ANONYMOUS = None
OTHER = 'contributor2'
USER = 'contributor'
MODERATOR = 'moderator'


def headers_of(username, **headers):
    headers.setdefault('User-Agent', FIREFOX)
    return auth_headers(username=username, headers=headers) if username else headers


@pytest.fixture
def route(session, user_ids):
    route = Route(
        activities=['skitouring'],
        elevation_max=1500,
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635961 5723624)'),
        locales=[RouteLocale(lang='en', title='Mont Blanc from the air')],
    )
    session.add(route)
    session.flush()
    create_new_version(route, user_ids['contributor'])
    return route


def make_outing(session, user_ids, route, **attributes):
    """Return an outing of `contributor`, with `view_count` views."""
    view_count = attributes.pop('view_count', 0)
    outing = Outing(
        activities=['skitouring'],
        date_start=date(2016, 1, 1),
        date_end=date(2016, 1, 1),
        locales=[OutingLocale(lang='en', title='Mont Blanc', weather='sunny')],
        geometry=DocumentGeometry(geom='SRID=3857;POINT(635961 5723624)'),
        **attributes,
    )
    session.add(outing)
    session.flush()
    user_id = user_ids['contributor']
    create_new_version(outing, user_id)
    scenarios.add_association(
        session,
        Association.create(parent_document=route, child_document=outing),
        user_id=user_id,
    )
    scenarios.add_association(
        session,
        Association(
            parent_document_id=user_id,
            parent_document_type=USERPROFILE_TYPE,
            child_document_id=outing.document_id,
            child_document_type=OUTING_TYPE,
        ),
        user_id=user_id,
    )
    set_view_count(session, outing.document_id, view_count)
    return outing


def set_view_count(session, document_id, view_count):
    # as the job adding the views counted in Redis
    session.execute(
        sa.update(Document)
        .where(Document.document_id == document_id)
        .values(view_count=view_count)
    )
    session.flush()


@pytest.fixture
def outing(session, user_ids, route):
    # private, as the outings are by default
    return make_outing(session, user_ids, route, view_count=42)


@pytest.fixture
def public_outing(session, user_ids, route):
    return make_outing(session, user_ids, route, view_count=42, public_view_count=True)


@pytest.fixture
def view_counter(client):
    counter = client.registry.view_counter
    counter.redis.delete(counter.key, counter.processing_key)
    yield counter
    counter.redis.delete(counter.key, counter.processing_key)


def get(client, outing, username=ANONYMOUS, query='', status=200, **headers):
    return client.get(
        f'/outings/{outing.document_id}{query}',
        headers=headers_of(username, **headers),
        status=status,
    )


def shown(client, outing, username, query=''):
    body = get(client, outing, username, query).json
    return body['view_count'], body['public_view_count']


# Reading


@pytest.mark.parametrize(
    ('username', 'expected'),
    [
        (ANONYMOUS, (None, False)),
        (OTHER, (None, False)),
        (USER, (42, False)),
        # a moderator may change the setting, but is not a user of the outing
        (MODERATOR, (None, False)),
    ],
)
def test_get_private(client, outing, username, expected):
    # by default, only the users of the outing see its views
    assert shown(client, outing, username) == expected
    assert shown(client, outing, username, '?cook=en') == expected


@pytest.mark.parametrize('username', [ANONYMOUS, OTHER, USER, MODERATOR])
def test_get_public(client, public_outing, username):
    assert shown(client, public_outing, username) == (42, True)
    assert shown(client, public_outing, username, '?cook=en') == (42, True)


def test_get_private_no_query(client, outing, monkeypatch):
    # the views are not read for a reader who may not see them
    def no_query(document_id):
        raise AssertionError('view_count was read')

    monkeypatch.setattr('c2corg_api.views.outing.read_view_count', no_query)
    assert shown(client, outing, ANONYMOUS) == (None, False)
    assert shown(client, outing, OTHER) == (None, False)


@pytest.mark.parametrize('username', [ANONYMOUS, USER, MODERATOR])
def test_get_edit(client, outing, username):
    # the edit form gets the setting, not the views
    body = get(client, outing, username, '?e=1').json
    assert body['public_view_count'] is False
    assert 'view_count' not in body


def test_get_alternately(client, outing):
    # the cached document is completed for each reader, in any order
    for _ in range(2):
        assert shown(client, outing, USER) == (42, False)
        assert shown(client, outing, ANONYMOUS) == (None, False)


def test_view_count_not_cached(client, session, public_outing):
    # the views change without a new version of the outing
    assert shown(client, public_outing, ANONYMOUS) == (42, True)
    set_view_count(session, public_outing.document_id, 50)
    assert shown(client, public_outing, ANONYMOUS) == (50, True)


def test_etag(client, session, outing):
    anonymous = get(client, outing).headers['ETag']
    user = get(client, outing, USER).headers['ETag']
    assert anonymous != user

    # same reader, same answer: not modified
    get(client, outing, USER, status=304, **{'If-None-Match': user})
    get(client, outing, status=304, **{'If-None-Match': anonymous})

    # the answer to another reader is not the one of this reader
    body = get(client, outing, USER, **{'If-None-Match': anonymous}).json
    assert body['view_count'] == 42

    # nor is the answer of before the views were added
    set_view_count(session, outing.document_id, 43)
    body = get(client, outing, USER, **{'If-None-Match': user}).json
    assert body['view_count'] == 43


def test_cache_headers(client, outing, public_outing):
    response = get(client, outing)
    assert response.headers['Vary'] == 'Authorization'
    assert 'Cache-Control' not in response.headers

    # the views of a private counter, for a user of the outing
    response = get(client, outing, USER)
    assert response.headers['Vary'] == 'Authorization'
    assert response.headers['Cache-Control'] == 'private'

    # public: the same answer for everyone
    response = get(client, public_outing, USER)
    assert response.headers['Vary'] == 'Authorization'
    assert 'Cache-Control' not in response.headers


def test_add_vary_keeps_the_others():
    request = SimpleNamespace(response=SimpleNamespace(headers={'Vary': 'Origin'}))
    add_vary(request, 'Authorization')
    add_vary(request, 'authorization')
    assert request.response.headers['Vary'] == 'Origin, Authorization'


def test_get_redirected(client, session, outing, public_outing):
    outing.redirects_to = public_outing.document_id
    session.flush()
    body = get(client, outing, USER).json
    assert body['redirects_to'] == public_outing.document_id
    assert 'view_count' not in body


def test_collection(client, outing, public_outing):
    for username in (ANONYMOUS, USER, MODERATOR):
        body = client.get('/outings', headers=headers_of(username)).json
        ids = {doc['document_id'] for doc in body['documents']}
        assert {outing.document_id, public_outing.document_id} <= ids
        for doc in body['documents']:
            assert 'view_count' not in doc
            assert 'public_view_count' not in doc


def test_other_documents(client, route):
    # only the outings get the counter
    body = client.get(f'/routes/{route.document_id}').json
    assert 'view_count' not in body
    assert 'public_view_count' not in body


# Counting


def counted(counter, document_id):
    value = counter.redis.hget(counter.key, document_id)
    return int(value) if value is not None else 0


def test_private_counter_still_counts(client, view_counter, outing):
    # a private counter counts the views of everyone, its users included
    get(client, outing)
    get(client, outing, OTHER)
    get(client, outing, USER)
    assert counted(view_counter, outing.document_id) == 3


def test_not_a_view_not_counted(client, view_counter, outing):
    # the reads of the UI that are not views (favourites, offline, printing...)
    get(client, outing, query='?cook=en&view=0')
    get(client, outing, USER, query='?view=0')
    assert counted(view_counter, outing.document_id) == 0
    get(client, outing, query='?cook=en&view=1')
    assert counted(view_counter, outing.document_id) == 1


# Writing


def put_body(outing, route, user_ids, **attributes):
    locale = outing.locales[0]
    document = {
        'document_id': outing.document_id,
        'version': outing.version,
        'activities': ['skitouring'],
        'date_start': '2016-01-01',
        'date_end': '2016-01-01',
        'locales': [
            {
                'lang': 'en',
                'title': locale.title,
                'weather': locale.weather,
                'version': locale.version,
            }
        ],
        'associations': {
            'users': [{'document_id': user_ids['contributor']}],
            'routes': [{'document_id': route.document_id}],
        },
    }
    document.update(attributes)
    return {'message': 'Update', 'document': document}


def put(client, outing, body, username, status=200):
    send_json(
        client,
        'put',
        f'/outings/{outing.document_id}',
        body,
        headers=headers_of(username),
        status=status,
    )


def stored(session, outing):
    session.expire_all()
    return session.get(Outing, outing.document_id)


def test_put_public(client, session, user_ids, route, outing):
    version = outing.version
    body = put_body(outing, route, user_ids, public_view_count=True)
    put(client, outing, body, USER)
    current = stored(session, outing)
    assert current.public_view_count is True
    # versioned, as the other attributes
    assert current.version == version + 1
    archive = (
        session.query(ArchiveOuting)
        .filter(ArchiveOuting.document_id == outing.document_id)
        .filter(ArchiveOuting.version == current.version)
        .one()
    )
    assert archive.public_view_count is True
    assert shown(client, outing, ANONYMOUS) == (42, True)


def test_put_private(client, session, user_ids, route, public_outing):
    body = put_body(public_outing, route, user_ids, public_view_count=False)
    put(client, public_outing, body, USER)
    assert stored(session, public_outing).public_view_count is False
    assert shown(client, public_outing, ANONYMOUS) == (None, False)
    assert shown(client, public_outing, USER) == (42, False)


@pytest.mark.parametrize('username', [USER, MODERATOR])
@pytest.mark.parametrize('given', [{}, {'public_view_count': None}])
def test_put_without_setting(
    client, session, user_ids, route, public_outing, username, given
):
    # a client which does not know the setting (or sends null) does not change it
    body = put_body(public_outing, route, user_ids, elevation_max=1600, **given)
    put(client, public_outing, body, username)
    current = stored(session, public_outing)
    assert current.elevation_max == 1600
    assert current.public_view_count is True


def test_put_unchanged_setting_no_version(
    client, session, user_ids, route, public_outing
):
    # saving the outing as it is does not make a new version
    versions = session.query(DocumentVersion).filter_by(
        document_id=public_outing.document_id
    )
    count = versions.count()
    version = public_outing.version
    body = put_body(public_outing, route, user_ids, public_view_count=True)
    put(client, public_outing, body, USER)
    assert stored(session, public_outing).version == version
    assert versions.count() == count


def test_put_moderator(client, session, user_ids, route, public_outing):
    # as for the other attributes of an outing, a moderator may change it
    body = put_body(public_outing, route, user_ids, public_view_count=False)
    put(client, public_outing, body, MODERATOR)
    assert stored(session, public_outing).public_view_count is False


def test_put_other_user(client, session, user_ids, route, outing):
    body = put_body(outing, route, user_ids, public_view_count=True)
    put(client, outing, body, OTHER, status=403)
    assert stored(session, outing).public_view_count is False


def test_put_view_count_ignored(client, session, user_ids, route, outing):
    body = put_body(outing, route, user_ids, view_count=1000, elevation_max=1600)
    put(client, outing, body, USER)
    current = stored(session, outing)
    assert current.elevation_max == 1600
    assert current.view_count == 42


def post_body(route, user_ids, **attributes):
    body = {
        'activities': ['skitouring'],
        'date_start': '2016-01-01',
        'date_end': '2016-01-01',
        'locales': [{'lang': 'en', 'title': 'Some nice loop'}],
        'associations': {
            'users': [{'document_id': user_ids['contributor']}],
            'routes': [{'document_id': route.document_id}],
        },
    }
    body.update(attributes)
    return body


def post(client, session, body):
    response = send_json(
        client, 'post', '/outings', body, headers=headers_of(USER), status=200
    )
    session.expire_all()
    return session.get(Outing, response.json['document_id'])


@pytest.mark.parametrize(
    ('given', 'expected'),
    [
        # private by default
        ({}, False),
        ({'public_view_count': None}, False),
        ({'public_view_count': False}, False),
        ({'public_view_count': True}, True),
    ],
)
def test_post(client, session, user_ids, route, given, expected):
    outing = post(client, session, post_body(route, user_ids, **given))
    assert outing.public_view_count is expected
    assert outing.versions[0].document_archive.public_view_count is expected


def test_post_view_count_ignored(client, session, user_ids, route):
    outing = post(client, session, post_body(route, user_ids, view_count=1000))
    assert outing.view_count == 0


# Migration


def load_migration():
    path = os.path.join(
        alembic_scripts_folder,
        'versions',
        'c4e9a2f7d1b3_add_public_view_count_to_outings.py',
    )
    spec = importlib.util.spec_from_file_location('migration_c4e9a2f7d1b3', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def columns(connection, table):
    return {
        column['name']: column
        for column in sa.inspect(connection).get_columns(table, schema='guidebook')
    }


def test_migration(db_connection, outing):
    # in the transaction of the test: rolled back after it
    migration = load_migration()
    assert migration.down_revision == '2d710311ac56'
    with Operations.context(MigrationContext.configure(db_connection)):
        migration.downgrade()
        for table in ('outings', 'outings_archives'):
            assert 'public_view_count' not in columns(db_connection, table)

        migration.upgrade()
        for table in ('outings', 'outings_archives'):
            column = columns(db_connection, table)['public_view_count']
            assert not column['nullable']
            # the views of the existing outings are private
            values = db_connection.execute(
                sa.select(sa.column('public_view_count'))
                .distinct()
                .select_from(sa.table(table, schema='guidebook'))
            ).scalars()
            assert set(values) == {False}
