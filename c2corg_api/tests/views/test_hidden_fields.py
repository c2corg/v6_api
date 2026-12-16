"""The fields a document does not show by its type are cleared on save."""

import pytest

from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.document_history import DocumentVersion
from c2corg_api.models.outing import Outing
from c2corg_api.models.route import Route, RouteLocale
from c2corg_api.models.waypoint import Waypoint, WaypointLocale
from c2corg_api.tests import auth_headers, send_json
from c2corg_api.views.document import create_new_version


def _add(session, document, user_id):
    session.add(document)
    session.flush()
    create_new_version(document, user_id)
    return document


@pytest.fixture
def hut(session, user_ids):
    return _add(
        session,
        Waypoint(
            waypoint_type='hut',
            elevation=2500,
            custodianship='accessible_when_wardened',
            blanket_unstaffed=True,
            locales=[
                WaypointLocale(
                    lang='fr',
                    title='Refuge',
                    description='Le refuge.',
                    access='[[routes/5657|La voie normale]]',
                )
            ],
            geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
        ),
        user_ids['contributor'],
    )


@pytest.fixture
def route(session, user_ids):
    return _add(
        session,
        Route(
            activities=['skitouring'],
            glacier_gear='glacier_crampons',
            ski_rating='3.1',
            locales=[RouteLocale(lang='fr', title='Couloir', slope='40°')],
            geometry=DocumentGeometry(
                geom='SRID=3857;POINT(635961 5723624)',
                geom_detail='SRID=3857;LINESTRING(635956 5723604, 635966 5723644)',
            ),
        ),
        user_ids['contributor'],
    )


def _put(client, path, document):
    send_json(
        client,
        'put',
        f'{path}/{document["document_id"]}',
        {'message': 'Update', 'document': document},
        headers=auth_headers(username='moderator'),
    )


def test_type_change_clears_the_fields_of_the_old_type(client, session, hut):
    """A hut changed into a bivouac loses its keeper and its access text."""
    locale = hut.locales[0]
    _put(
        client,
        '/waypoints',
        {
            'document_id': hut.document_id,
            'version': hut.version,
            'waypoint_type': 'bivouac',
            'elevation': 2500,
            # sent back as the edit form got them
            'custodianship': 'accessible_when_wardened',
            'blanket_unstaffed': True,
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Refuge',
                    'description': 'Le refuge.',
                    'access': '[[routes/5657|La voie normale]]',
                    'version': locale.version,
                }
            ],
        },
    )
    session.expire_all()
    waypoint = session.get(Waypoint, hut.document_id)
    assert waypoint.custodianship is None
    assert waypoint.blanket_unstaffed is None
    assert waypoint.locales[0].access is None
    assert waypoint.locales[0].description == 'Le refuge.'

    # the history keeps them
    first = (
        session.query(DocumentVersion)
        .filter(DocumentVersion.document_id == hut.document_id)
        .order_by(DocumentVersion.id)
        .first()
    )
    assert first.document_archive.custodianship == 'accessible_when_wardened'
    assert first.document_locales_archive.access.startswith('[[routes/5657')


def test_new_outing_keeps_only_the_ratings_of_its_activities(
    client, session, user_ids, route
):
    """The ratings of a mountain route are not kept on a rock climbing outing."""
    body = send_json(
        client,
        'post',
        '/outings',
        {
            'activities': ['rock_climbing'],
            'date_start': '2026-07-01',
            'date_end': '2026-07-01',
            'rock_free_rating': '5c',
            'engagement_rating': 'II',
            'height_diff_difficulties': 300,
            'ski_rating': '3.1',
            'locales': [{'lang': 'fr', 'title': 'Grimpe'}],
            'associations': {
                'users': [{'document_id': user_ids['contributor']}],
                'routes': [{'document_id': route.document_id}],
            },
        },
        headers=auth_headers(username='contributor'),
    ).json
    outing = session.get(Outing, body['document_id'])
    assert outing.rock_free_rating == '5c'
    assert outing.engagement_rating is None
    assert outing.height_diff_difficulties is None
    assert outing.ski_rating is None


def test_activity_change_resets_a_column_with_a_default(client, session, route, hut):
    """glacier_gear goes back to its default "no", not to null."""
    locale = route.locales[0]
    _put(
        client,
        '/routes',
        {
            'document_id': route.document_id,
            'version': route.version,
            'activities': ['via_ferrata'],
            'glacier_gear': 'glacier_crampons',
            'locales': [{'lang': 'fr', 'title': 'Couloir', 'version': locale.version}],
            'associations': {'waypoints': [{'document_id': hut.document_id}]},
        },
    )
    session.expire_all()
    updated = session.get(Route, route.document_id)
    assert updated.glacier_gear == 'no'
    assert updated.ski_rating is None
    assert updated.locales[0].slope is None


def test_a_save_without_hidden_values_makes_no_new_version(client, session, route, hut):
    """Nothing to clear: saving the same document changes nothing."""
    locale = route.locales[0]
    _put(
        client,
        '/routes',
        {
            'document_id': route.document_id,
            'version': route.version,
            'activities': ['skitouring'],
            'glacier_gear': 'glacier_crampons',
            'ski_rating': '3.1',
            'locales': [
                {
                    'lang': 'fr',
                    'title': 'Couloir',
                    'slope': '40°',
                    'version': locale.version,
                }
            ],
            'associations': {'waypoints': [{'document_id': hut.document_id}]},
        },
    )
    versions = (
        session.query(DocumentVersion)
        .filter(DocumentVersion.document_id == route.document_id)
        .count()
    )
    assert versions == 1


def test_derived_rating_stays_cleared(client, session, user_ids, hut):
    """The public transport rating is not computed for a slacklining route."""
    body = send_json(
        client,
        'post',
        '/routes',
        {
            'activities': ['slacklining'],
            'slackline_type': 'slackline',
            'route_length': 20,
            'locales': [{'lang': 'fr', 'title': 'Ligne'}],
            'associations': {'waypoints': [{'document_id': hut.document_id}]},
        },
        headers=auth_headers(username='contributor'),
    ).json
    session.expire_all()
    assert session.get(Route, body['document_id']).public_transportation_rating is None
