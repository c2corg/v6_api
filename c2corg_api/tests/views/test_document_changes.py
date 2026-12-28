import datetime
from dataclasses import dataclass

import pytest

from c2corg_api.models.article import Article
from c2corg_api.models.book import Book
from c2corg_api.models.document import DocumentGeometry, DocumentLocale, UpdateType
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.models.outing import Outing, OutingLocale
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.topo_map import TopoMap
from c2corg_api.models.user_profile import UserProfile
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.tests import invalid_parameters
from c2corg_api.tests.views.test_feed import get_document_ids
from c2corg_api.views.document import create_new_version, update_version

PREFIX = '/documents/changes'


@dataclass
class Docs:
    """The documents of the tests, built by `docs`."""

    waypoint1: Waypoint
    waypoint2: Waypoint
    waypoint3: Waypoint
    route1: Route
    outing: Outing
    profile2: UserProfile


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
    session.flush()
    create_new_version(waypoint1, contributor_id)
    session.flush()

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
    create_new_version(waypoint2, contributor_id)
    session.flush()

    waypoint3 = Waypoint(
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
    session.add(waypoint3)
    session.flush()
    create_new_version(waypoint3, contributor_id)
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
    session.flush()
    create_new_version(route1, contributor_id)
    session.flush()

    outing = Outing(
        activities=['skitouring'],
        date_start=datetime.date(2016, 1, 1),
        date_end=datetime.date(2016, 1, 1),
        elevation_max=1500,
        elevation_min=700,
        height_diff_up=800,
        height_diff_down=800,
    )
    session.add(outing)
    session.flush()
    create_new_version(outing, contributor_id)
    session.flush()

    profile2 = UserProfile(categories=['amateur'])
    session.add(profile2)
    session.flush()
    return Docs(
        waypoint1=waypoint1,
        waypoint2=waypoint2,
        waypoint3=waypoint3,
        route1=route1,
        outing=outing,
        profile2=profile2,
    )


def test_counts(session):
    # besides these documents, the profiles of the global test users have
    # a version per locale (7, the contributor has two) and a history
    # entry each (6)
    version_count = session.query(DocumentVersion).count()
    assert 4 + 7 == version_count

    hist_meta_count = session.query(HistoryMetaData).count()
    assert 5 + 6 == hist_meta_count


def test_get_changes(client, docs):
    response = client.get(PREFIX, status=200)
    body = response.json

    assert 'total' not in body
    assert 'pagination_token' in body
    assert 'feed' in body

    feed = body['feed']
    assert 4 == len(feed)

    for doc in feed:
        assert doc['document']['type'] != 'o'
        assert doc['document']['type'] != 'u'

    # check that the change for the route (latest change) is listed first
    latest_change = feed[0]

    assert docs.route1.document_id == latest_change['document']['document_id']


def test_get_changes_empty(client):
    response = client.get(PREFIX + '?token=0', status=200)
    body = response.json

    assert 'pagination_token' not in body
    assert 'feed' in body

    feed = body['feed']
    assert 0 == len(feed)


def test_get_changes_paginated(client, docs):
    response = client.get(PREFIX + '?limit=2', status=200)
    body = response.json

    document_ids = get_document_ids(body)
    assert 2 == len(document_ids)
    assert document_ids == [docs.route1.document_id, docs.waypoint3.document_id]
    pagination_token = body['pagination_token']

    # last 2 changes
    response = client.get(PREFIX + '?limit=2&token=' + pagination_token, status=200)
    body = response.json

    document_ids = get_document_ids(body)
    assert 2 == len(document_ids)
    assert document_ids == [docs.waypoint2.document_id, docs.waypoint1.document_id]
    pagination_token = body['pagination_token']

    # empty response
    response = client.get(PREFIX + '?limit=2&token=' + pagination_token, status=200)
    body = response.json

    feed = body['feed']
    assert 0 == len(feed)


def test_get_changes_pagination_invalid_format(client):
    response = client.get(PREFIX + '?token=invalid-token', status=422)
    assert ('query', 'token', 'invalid format') in invalid_parameters(response)


def test_get_changes_userid_invalid_format(client):
    response = client.get(PREFIX + '?u=invalid-user_id', status=422)
    assert ('query', 'u', 'invalid u') in invalid_parameters(response)


def test_get_changes_marks_the_moderators(client, session, user_ids, docs):
    docs.waypoint1.elevation = 2001
    session.flush()
    update_version(
        docs.waypoint1, user_ids['moderator'], 'elevation', [UpdateType.FIGURES], []
    )
    session.flush()

    feed = client.get(PREFIX, status=200).json['feed']

    # the change of the moderator is the latest one
    assert feed[0]['user']['user_id'] == user_ids['moderator']
    assert feed[0]['user']['moderator'] is True
    assert all(change['user']['moderator'] is False for change in feed[1:])


def _create(session, document, user_id):
    session.add(document)
    session.flush()
    create_new_version(document, user_id)
    session.flush()
    return document


def _changes(client, query, status=200):
    return client.get(f'{PREFIX}?{query}', status=status).json


def test_filter_by_type(client, docs):
    body = _changes(client, 't=w')
    assert get_document_ids(body) == [
        docs.waypoint3.document_id,
        docs.waypoint2.document_id,
        docs.waypoint1.document_id,
    ]

    body = _changes(client, 't=r,w')
    assert len(body['feed']) == 4

    # an empty value is no filter
    assert get_document_ids(_changes(client, 't=')) == get_document_ids(body)


def test_filter_by_type_outings(client, session, user_ids, docs):
    # left out by default, listed when asked for
    outing = _create(
        session,
        Outing(
            activities=['skitouring'],
            date_start=datetime.date(2016, 1, 1),
            date_end=datetime.date(2016, 1, 1),
            locales=[OutingLocale(lang='fr', title='Mont Blanc')],
        ),
        user_ids['contributor'],
    )

    assert outing.document_id not in get_document_ids(_changes(client, ''))
    body = _changes(client, 't=o,r')
    assert get_document_ids(body) == [outing.document_id, docs.route1.document_id]


def test_filter_by_type_with_few_documents(client, session, user_ids, docs):
    # the types with few documents are found from their documents: the same
    # answer and pagination
    contributor_id = user_ids['contributor']
    article = _create(
        session,
        Article(
            categories=['site_info'],
            activities=['hiking'],
            article_type='collab',
            locales=[DocumentLocale(lang='fr', title='Article')],
        ),
        contributor_id,
    )
    book = _create(
        session,
        Book(
            activities=['hiking'],
            book_types=['biography'],
            locales=[DocumentLocale(lang='en', title='Book')],
        ),
        contributor_id,
    )
    topo_map = _create(
        session,
        TopoMap(
            editor='IGN',
            scale='25000',
            code='3431OT',
            locales=[DocumentLocale(lang='fr', title='Map')],
        ),
        contributor_id,
    )

    body = _changes(client, 't=c,b')
    assert get_document_ids(body) == [book.document_id, article.document_id]

    body = _changes(client, 't=m,c,b&limit=2')
    assert get_document_ids(body) == [topo_map.document_id, book.document_id]
    body = _changes(client, f't=m,c,b&limit=2&token={body["pagination_token"]}')
    assert get_document_ids(body) == [article.document_id]

    body = _changes(client, 't=c,b&l=en')
    assert get_document_ids(body) == [book.document_id]

    # with a type of many documents, the history is walked back
    body = _changes(client, 't=c,r')
    assert get_document_ids(body) == [article.document_id, docs.route1.document_id]


def test_filter_by_type_invalid(client):
    # the profiles are not in the document changes
    for value in ('u', 'w,u', 'xx'):
        response = client.get(f'{PREFIX}?t={value}', status=422)
        assert invalid_parameters(response) == [('query', 't', 'invalid t')]


def test_filter_by_lang(client, docs):
    body = _changes(client, 'l=en')
    assert get_document_ids(body) == [
        docs.waypoint3.document_id,
        docs.waypoint2.document_id,
    ]
    assert {change['lang'] for change in body['feed']} == {'en'}

    body = _changes(client, 'l=fr,de')
    assert get_document_ids(body) == [
        docs.route1.document_id,
        docs.waypoint1.document_id,
    ]

    assert _changes(client, 'l=zh')['feed'] == []


def test_filter_by_lang_of_a_shared_change(client, session, user_ids):
    # a change of the figures adds a version to each locale: only the one of
    # the language asked for is listed
    waypoint = _create(
        session,
        Waypoint(
            waypoint_type='summit',
            elevation=3000,
            geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
            locales=[
                WaypointLocale(lang='fr', title='Pointe'),
                WaypointLocale(lang='de', title='Spitze'),
            ],
        ),
        user_ids['contributor'],
    )
    waypoint.elevation = 3001
    session.flush()
    update_version(
        waypoint, user_ids['moderator'], 'elevation', [UpdateType.FIGURES], []
    )
    session.flush()

    feed = _changes(client, f'l=de&u={user_ids["moderator"]}')['feed']
    assert [(c['document']['document_id'], c['lang']) for c in feed] == [
        (waypoint.document_id, 'de')
    ]
    # the versions of both locales without the filter
    feed = _changes(client, f'u={user_ids["moderator"]}')['feed']
    assert sorted(c['lang'] for c in feed) == ['de', 'fr']


def test_filter_by_lang_invalid(client):
    response = client.get(f'{PREFIX}?l=fr,xx', status=422)
    assert invalid_parameters(response) == [('query', 'l', 'invalid l')]


def test_filter_by_quality(client, session, docs):
    # the quality of the document now: its versions written as a draft too
    docs.route1.quality = 'fine'
    docs.waypoint2.quality = 'great'
    session.flush()

    # from a quality to another, as the document lists
    body = _changes(client, 'qa=medium,fine')
    assert get_document_ids(body) == [docs.route1.document_id]
    assert body['feed'][0]['document']['quality'] == 'fine'

    # from a quality to the best one
    body = _changes(client, 'qa=fine')
    assert get_document_ids(body) == [
        docs.route1.document_id,
        docs.waypoint2.document_id,
    ]

    body = _changes(client, 'qa=draft,draft')
    assert get_document_ids(body) == [
        docs.waypoint3.document_id,
        docs.waypoint1.document_id,
    ]

    # from a better quality to a worse one: nothing
    assert _changes(client, 'qa=great,draft')['feed'] == []


def test_filter_by_quality_invalid(client):
    for value in ('perfect', 'draft,perfect', 'empty,draft,great'):
        response = client.get(f'{PREFIX}?qa={value}', status=422)
        assert invalid_parameters(response) == [('query', 'qa', 'invalid qa')]


def test_filters_together(client, session, user_ids, docs):
    docs.waypoint2.quality = 'great'
    session.flush()
    contributor_id = user_ids['contributor']

    body = _changes(client, f't=w&l=en&qa=great,great&u={contributor_id}')
    assert get_document_ids(body) == [docs.waypoint2.document_id]

    body = _changes(client, f't=w&l=en&u={user_ids["moderator"]}')
    assert body['feed'] == []

    # and the pagination
    body = _changes(client, 't=w&l=en&limit=1')
    assert get_document_ids(body) == [docs.waypoint3.document_id]
    body = _changes(client, f't=w&l=en&limit=1&token={body["pagination_token"]}')
    assert get_document_ids(body) == [docs.waypoint2.document_id]
