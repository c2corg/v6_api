import datetime
from dataclasses import dataclass

import pytest

from c2corg_api.models.article import Article
from c2corg_api.models.association import Association, AssociationLog
from c2corg_api.models.document import DocumentGeometry, DocumentLocale
from c2corg_api.models.feed import update_feed_document_create
from c2corg_api.models.image import Image
from c2corg_api.models.outing import OUTING_TYPE, Outing
from c2corg_api.models.route import Route
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.models.waypoint import Waypoint
from c2corg_api.models.xreport import Xreport, XreportLocale
from c2corg_api.tests import (
    assert_error,
    assert_errors_contain,
    assert_not_notified_es,
    assert_notified_es,
    auth_headers,
    get_feed_change,
    send_json,
)
from c2corg_api.tests.views import scenarios
from c2corg_api.views.document import create_new_version

PREFIX = '/associations'


@dataclass
class Docs:
    """The documents of the tests, built by `docs`."""

    waypoint1: Waypoint
    waypoint2: Waypoint
    waypoint3: Waypoint
    route1: Route
    route2: Route
    image1: Image
    article1: Article
    article2: Article
    report1: Xreport
    outing: Outing


@pytest.fixture(autouse=True)
def docs(session, user_ids) -> Docs:
    user_id = user_ids['contributor']

    waypoint1 = Waypoint(waypoint_type='summit', elevation=2203)
    session.add(waypoint1)

    waypoint2 = Waypoint(waypoint_type='summit', elevation=200)
    session.add(waypoint2)
    session.flush()

    waypoint3 = Waypoint(
        waypoint_type='summit',
        elevation=200,
        redirects_to=waypoint1.document_id,
    )
    session.add(waypoint3)

    route1 = Route(activities=['skitouring'])
    session.add(route1)
    session.add(waypoint2)

    route2 = Route(activities=['skitouring'])
    session.add(route2)

    image1 = Image(
        filename='image.jpg',
        locales=[DocumentLocale(lang='en', title='Mont Blanc from the air')],
    )
    session.add(image1)
    session.flush()
    create_new_version(image1, user_id)

    article1 = Article(
        categories=['site_info'],
        activities=['hiking'],
        article_type='collab',
        locales=[DocumentLocale(lang='en', title="Lac d'Annecy")],
    )
    session.add(article1)
    session.flush()
    create_new_version(article1, user_id)

    article2 = Article(
        categories=['site_info'],
        activities=['hiking'],
        article_type='personal',
        locales=[DocumentLocale(lang='en', title="Lac d'Annecy")],
    )
    session.add(article2)
    session.flush()
    create_new_version(article2, user_id)

    report1 = Xreport(
        event_activity='alpine_climbing',
        locales=[XreportLocale(lang='en', title="Lac d'Annecy")],
    )
    session.add(report1)
    session.flush()
    create_new_version(report1, user_id)

    outing = Outing(
        activities=['skitouring'],
        date_start=datetime.date(2016, 1, 1),
        date_end=datetime.date(2016, 1, 1),
    )
    session.add(outing)
    session.flush()

    session.add(
        Association(
            parent_document_id=user_id,
            parent_document_type=USERPROFILE_TYPE,
            child_document_id=outing.document_id,
            child_document_type=OUTING_TYPE,
        )
    )

    update_feed_document_create(outing, user_id)
    session.flush()

    # create a 2nd feed entry for the outing
    feed_change = get_feed_change(session, outing.document_id)
    user_id = user_ids['moderator']
    feed_change2 = feed_change.copy()
    feed_change2.change_type = 'added_photos'
    feed_change2.user_id = user_id
    feed_change2.user_ids = list(set(feed_change.user_ids).union([user_id]))
    session.add(feed_change2)
    session.flush()
    return Docs(
        waypoint1=waypoint1,
        waypoint2=waypoint2,
        waypoint3=waypoint3,
        route1=route1,
        route2=route2,
        image1=image1,
        article1=article1,
        article2=article2,
        report1=report1,
        outing=outing,
    )


def test_add_association_unauthorized(client):
    send_json(client, 'post', PREFIX, {}, status=403)


def test_add_association(client, session, queue_config, docs):
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    association = session.get(
        Association, (docs.waypoint1.document_id, docs.waypoint2.document_id)
    )
    assert association is not None

    association_log = (
        session.query(AssociationLog)
        .filter(AssociationLog.parent_document_id == docs.waypoint1.document_id)
        .filter(AssociationLog.child_document_id == docs.waypoint2.document_id)
        .one()
    )
    assert association_log.is_creation is True
    assert association_log.user_id is not None

    assert_notified_es(queue_config)

    scenarios.check_cache_version(session, docs.waypoint1.document_id, 2)
    scenarios.check_cache_version(session, docs.waypoint2.document_id, 2)


def test_add_association_wa(client, session, docs):
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.article1.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    association = session.get(
        Association, (docs.waypoint1.document_id, docs.article1.document_id)
    )
    assert association is not None

    association_log = (
        session.query(AssociationLog)
        .filter(AssociationLog.parent_document_id == docs.waypoint1.document_id)
        .filter(AssociationLog.child_document_id == docs.article1.document_id)
        .one()
    )
    assert association_log.is_creation is True
    assert association_log.user_id is not None

    scenarios.check_cache_version(session, docs.waypoint1.document_id, 2)
    scenarios.check_cache_version(session, docs.article1.document_id, 2)


def test_add_association_uo(client, session, user_ids, docs):
    contributor2 = user_ids['contributor2']
    request_body = {
        'parent_document_id': contributor2,
        'child_document_id': docs.outing.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    association = session.get(Association, (contributor2, docs.outing.document_id))
    assert association is not None

    # check that the feed change is updated
    feed_change = get_feed_change(
        session, docs.outing.document_id, change_type='updated'
    )
    assert feed_change is not None
    assert feed_change.change_type == 'updated'
    assert set(feed_change.user_ids) == set(
        [user_ids['contributor'], user_ids['contributor2']]
    )

    # check that the participants of the 2nd feed change are also updated
    feed_change = get_feed_change(
        session, docs.outing.document_id, change_type='added_photos'
    )
    assert feed_change is not None
    assert set(feed_change.user_ids) == set(
        [
            user_ids['contributor'],
            user_ids['contributor2'],
            user_ids['moderator'],
        ]
    )


def test_add_association_uo_no_rights(client, user_ids, docs):
    """Check that associations with outings can only be changed by users
    associated to the outing or moderators.
    """
    contributor2 = user_ids['contributor2']
    request_body = {
        'parent_document_id': contributor2,
        'child_document_id': docs.outing.document_id,
    }
    headers = auth_headers(username='contributor2')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )
    body = response.json

    assert_error(
        body['errors'],
        'associations.outings',
        f'no rights to modify associations with outing {docs.outing.document_id}',
    )


@pytest.mark.parametrize(
    ('username', 'status'), [('contributor', 400), ('moderator', 200)]
)
def test_add_association_both_protected(client, session, docs, username, status):
    docs.waypoint1.protected = True
    docs.waypoint2.protected = True
    session.flush()
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    body = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=auth_headers(username=username),
        status=status,
    )

    association = session.get(
        Association, (docs.waypoint1.document_id, docs.waypoint2.document_id)
    )
    if status == 400:
        assert_errors_contain(
            body.json,
            'association',
            'no rights to associate the protected documents '
            f'{docs.waypoint1.document_id} and {docs.waypoint2.document_id}',
        )
        assert association is None
    else:
        assert association is not None


def test_add_association_one_protected(client, session, docs):
    """A protected document is associated from a document the user may edit."""
    docs.waypoint1.protected = True
    session.flush()
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=auth_headers(username='contributor'),
        status=200,
    )


def test_add_association_wc_article_collab(client, docs):
    """Check that associations with articles can only be changed by
    everyone.
    """
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.article1.document_id,
    }
    headers = auth_headers(username='contributor2')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )


def test_add_association_wc_article_personal_unauthorized(client, session, docs):
    """Check that associations with personal articles can only be changed
    by the creator and moderators.
    """
    docs.article1.article_type = 'personal'
    session.flush()

    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.article1.document_id,
    }
    headers = auth_headers(username='contributor2')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )
    body = response.json

    assert_error(
        body['errors'],
        'associations.articles',
        f'no rights to modify associations with article {docs.article1.document_id}',
    )


def test_add_association_wc_article_personal_authorized(client, session, docs):
    """Check that associations with personal articles can only be changed
    by the creator and moderators.
    """
    docs.article1.article_type = 'personal'
    session.flush()

    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.article1.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )


def test_add_association_cc_article_personal_unauthorized(client, docs):
    """Check that associations with personal articles can only be changed
    by the creator and moderators.
    """
    request_body = {
        'parent_document_id': docs.article2.document_id,
        'child_document_id': docs.article1.document_id,
    }
    headers = auth_headers(username='contributor2')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )
    body = response.json

    assert_error(
        body['errors'],
        'associations.articles',
        f'no rights to modify associations with article {docs.article2.document_id}',
    )


def test_add_association_wi_image_personal_unauthorized(client, session, docs):
    """Check that associations with personal images can only be changed
    by the creator and moderators.
    """
    docs.image1.image_type = 'personal'
    session.flush()

    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.image1.document_id,
    }
    headers = auth_headers(username='contributor2')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )
    body = response.json

    assert_error(
        body['errors'],
        'associations.images',
        f'no rights to modify associations with image {docs.image1.document_id}',
    )


def test_add_association_wi_image_personal_authorized(client, session, docs):
    """Check that associations with personal images can only be changed
    by the creator and moderators.
    """
    docs.article1.article_type = 'personal'
    session.flush()

    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.image1.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )


def test_add_association_wx_xreport_unauthorized(client, docs):
    """Check that associations with x-reports can only be changed
    by the creator and moderators.
    """
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.report1.document_id,
    }
    headers = auth_headers(username='contributor2')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )
    body = response.json

    assert_error(
        body['errors'],
        'associations.xreports',
        f'no rights to modify associations with xreport {docs.report1.document_id}',
    )


def test_add_association_wx_xreport_authorized(client, docs):
    """Check that associations with x-reports can only be changed
    by the creator and moderators.
    """
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.report1.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )


def test_add_association_wc_xreport_article_unauthorized(client, session, docs):
    """Check an association between a xreport and article that both
    do not accept associations from contributor2.
    """
    docs.article1.article_type = 'personal'
    session.flush()

    request_body = {
        'parent_document_id': docs.report1.document_id,
        'child_document_id': docs.article1.document_id,
    }
    headers = auth_headers(username='contributor2')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )
    body = response.json

    assert_error(
        body['errors'],
        'associations.xreports',
        f'no rights to modify associations with xreport {docs.report1.document_id}',
    )
    assert_error(
        body['errors'],
        'associations.articles',
        f'no rights to modify associations with article {docs.article1.document_id}',
    )


def test_add_association_duplicate(client, docs):
    """Test that there is only one association between two documents."""
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    headers = auth_headers(username='contributor')

    # first association, ok
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    # 2nd association, fail
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )

    # back-link association also fails
    request_body = {
        'parent_document_id': docs.waypoint2.document_id,
        'child_document_id': docs.waypoint1.document_id,
    }
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )


def test_add_association_invalid(client, docs):
    request_body = {
        'parent_document_id': docs.route1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    headers = auth_headers(username='contributor')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )

    body = response.json
    assert body.get('status') == 'error'
    errors = body.get('errors')
    assert len(errors) == 1

    assert errors[0].get('name') == 'association'
    assert errors[0].get('description') == 'invalid association type'


def test_add_association_redirected_document(client, docs):
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint3.document_id,
    }
    headers = auth_headers(username='contributor')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )

    body = response.json
    assert body.get('status') == 'error'
    errors = body.get('errors')
    assert len(errors) == 1

    assert errors[0].get('name') == 'child_document_id'
    assert (
        errors[0].get('description') == 'child document does not exist or is redirected'
    )


def test_add_association_invalid_ids(client):
    request_body = {
        'parent_document_id': -99,
        'child_document_id': -999,
    }
    headers = auth_headers(username='contributor')
    response = send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=400,
    )

    body = response.json
    assert body.get('status') == 'error'
    errors = body.get('errors')
    assert len(errors) == 2

    assert errors[0].get('name') == 'parent_document_id'
    assert (
        errors[0].get('description')
        == 'parent document does not exist or is redirected'
    )

    assert errors[1].get('name') == 'child_document_id'
    assert (
        errors[1].get('description') == 'child document does not exist or is redirected'
    )


def test_add_association_no_es_update(client, queue_config, docs):
    """Tests that the search index is only updated for specific association
    types.
    """
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.image1.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    assert_not_notified_es(queue_config)


def test_delete_association_unauthorized(client):
    client.delete_json(PREFIX, {}, status=403)


def test_delete_association_not_existing(client, docs):
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    headers = auth_headers(username='contributor')

    client.delete_json(PREFIX, request_body, headers=headers, status=400)


def test_delete_association(client, session, queue_config, docs):
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    headers = auth_headers(username='moderator')

    # add association
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    # then delete it again
    client.delete_json(PREFIX, request_body, headers=headers, status=200)

    association = session.get(
        Association, (docs.waypoint1.document_id, docs.waypoint2.document_id)
    )
    assert association is None

    logs = (
        session.query(AssociationLog)
        .filter(AssociationLog.parent_document_id == docs.waypoint1.document_id)
        .filter(AssociationLog.child_document_id == docs.waypoint2.document_id)
        # written_at is the start of the transaction (now()): the same for
        # both logs when the test runs in one transaction, so also by id
        .order_by(AssociationLog.written_at, AssociationLog.id)
        .all()
    )
    assert logs[0].is_creation is True
    assert logs[1].is_creation is False

    assert_notified_es(queue_config)

    scenarios.check_cache_version(session, docs.waypoint1.document_id, 3)
    scenarios.check_cache_version(session, docs.waypoint2.document_id, 3)


def test_delete_association_non_moderator(client, docs):
    """For non-personal documents, a normal user can create associations
    but not delete them.
    """
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    headers = auth_headers(username='contributor')

    # add association
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    # then try to delete it again
    response = client.delete_json(PREFIX, request_body, headers=headers, status=400)
    body = response.json

    assert_error(
        body['errors'],
        'Bad Request',
        'no rights to modify associations between document '
        f'w ({docs.waypoint1.document_id}) and w ({docs.waypoint2.document_id})',
    )


def test_delete_association_fuzzy(client, session, docs):
    """Test that an association {parent: x, child: y} can be
    deleted with {parent: y, child: x}.
    """
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.waypoint2.document_id,
    }
    headers = auth_headers(username='moderator')

    # add association
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    # then delete it again, but by switching parent/child id
    request_body = {
        'parent_document_id': docs.waypoint2.document_id,
        'child_document_id': docs.waypoint1.document_id,
    }
    client.delete_json(PREFIX, request_body, headers=headers, status=200)

    association = session.get(
        Association, (docs.waypoint1.document_id, docs.waypoint2.document_id)
    )
    assert association is None


def test_delete_association_main_waypoint(client, session, docs):
    request_body = {
        'parent_document_id': docs.waypoint2.document_id,
        'child_document_id': docs.route1.document_id,
    }
    headers = auth_headers(username='contributor')

    # add association
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    # make the wp the main waypoint of the route
    docs.route1.main_waypoint_id = docs.waypoint2.document_id
    session.flush()

    # then try to delete the association
    response = client.delete_json(PREFIX, request_body, headers=headers, status=400)

    body = response.json
    assert body.get('status') == 'error'
    errors = body.get('errors')
    assert len(errors) == 1

    assert errors[0].get('name') == 'Bad Request'
    assert (
        errors[0].get('description') == 'as the main waypoint of the route, '
        'this waypoint can not be disassociated'
    )


def test_delete_association_uo(client, user_ids, docs):
    contributor2 = user_ids['contributor2']
    request_body = {
        'parent_document_id': contributor2,
        'child_document_id': docs.outing.document_id,
    }
    headers = auth_headers(username='contributor')

    # add association
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers,
        status=200,
    )

    # then delete it again
    client.delete_json(PREFIX, request_body, headers=headers, status=200)


def test_delete_association_uo_no_rights(client, user_ids, docs):
    """Try to delete an association to an outing with a user that has
    no permission to change this outing.
    """
    request_body = {
        'parent_document_id': user_ids['contributor'],
        'child_document_id': docs.outing.document_id,
    }

    headers = auth_headers(username='contributor2')
    client.delete_json(PREFIX, request_body, headers=headers, status=400)


def test_delete_association_wc_article_personal(client, session, docs):
    """Test that associations with personal articles require special
    rights.
    """
    docs.article1.article_type = 'personal'
    session.flush()

    # first create an association with the article
    request_body = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.article1.document_id,
    }
    headers1 = auth_headers(username='contributor')
    send_json(
        client,
        'post',
        PREFIX,
        request_body,
        headers=headers1,
        status=200,
    )

    # then try to delete the association again with a different user
    headers2 = auth_headers(username='contributor2')
    response = client.delete_json(PREFIX, request_body, headers=headers2, status=400)
    body = response.json

    assert_error(
        body['errors'],
        'Bad Request',
        'no rights to modify associations between document '
        f'w ({docs.waypoint1.document_id}) and c ({docs.article1.document_id})',
    )

    # but the original user can delete it
    client.delete_json(PREFIX, request_body, headers=headers1, status=200)


def test_delete_association_wp_r_last_waypoint(client, docs):
    request_body1 = {
        'parent_document_id': docs.waypoint2.document_id,
        'child_document_id': docs.route1.document_id,
    }
    headers = auth_headers(username='moderator')

    # add association
    send_json(
        client,
        'post',
        PREFIX,
        request_body1,
        headers=headers,
        status=200,
    )

    # try to delete the association
    response = client.delete_json(PREFIX, request_body1, headers=headers, status=400)

    body = response.json
    errors = body.get('errors')
    assert len(errors) == 1
    assert_error(
        errors,
        'Bad Request',
        'as the last waypoint of the route, this waypoint can not be disassociated',
    )

    # add a second waypoint
    request_body2 = {
        'parent_document_id': docs.waypoint1.document_id,
        'child_document_id': docs.route1.document_id,
    }
    send_json(
        client,
        'post',
        PREFIX,
        request_body2,
        headers=headers,
        status=200,
    )

    # now, the first waypoint can be unlinked
    client.delete_json(PREFIX, request_body1, headers=headers)


def test_delete_association_ro_last_route(client, docs):
    request_body1 = {
        'parent_document_id': docs.route1.document_id,
        'child_document_id': docs.outing.document_id,
    }
    headers = auth_headers(username='moderator')

    # add association
    send_json(
        client,
        'post',
        PREFIX,
        request_body1,
        headers=headers,
        status=200,
    )

    # try to delete the association
    response = client.delete_json(PREFIX, request_body1, headers=headers, status=400)

    body = response.json
    errors = body.get('errors')
    assert len(errors) == 1
    assert_error(
        errors,
        'Bad Request',
        'as the last route of the outing, this route can not be disassociated',
    )

    # add a second route
    request_body2 = {
        'parent_document_id': docs.route2.document_id,
        'child_document_id': docs.outing.document_id,
    }
    send_json(
        client,
        'post',
        PREFIX,
        request_body2,
        headers=headers,
        status=200,
    )

    # now, the first route can be unlinked
    client.delete_json(PREFIX, request_body1, headers=headers)


def test_delete_association_uo_last_user(client, docs, user_ids):
    request_body1 = {
        'parent_document_id': user_ids['contributor'],
        'child_document_id': docs.outing.document_id,
    }

    # the user of the outing can not leave it alone, nor a moderator remove them
    for username in ('contributor', 'moderator'):
        response = client.delete_json(
            PREFIX, request_body1, headers=auth_headers(username=username), status=400
        )
        errors = response.json.get('errors')
        assert len(errors) == 1
        assert_error(
            errors,
            'Bad Request',
            'as the last user of the outing, this user can not be disassociated',
        )

    # add a second user
    request_body2 = {
        'parent_document_id': user_ids['contributor2'],
        'child_document_id': docs.outing.document_id,
    }
    headers = auth_headers(username='contributor')
    send_json(client, 'post', PREFIX, request_body2, headers=headers, status=200)

    # now, the first user can leave the outing
    client.delete_json(PREFIX, request_body1, headers=headers)


def _link(client, parent_id, child_id, status=200, username='moderator'):
    send_json(
        client,
        'post',
        PREFIX,
        {'parent_document_id': parent_id, 'child_document_id': child_id},
        headers=auth_headers(username=username),
        status=status,
    )


def _unlink(
    client, parent_id, child_id, status=200, username='moderator', allow_orphan=False
):
    return client.delete_json(
        f'{PREFIX}?allow_orphan=true' if allow_orphan else PREFIX,
        {'parent_document_id': parent_id, 'child_document_id': child_id},
        headers=auth_headers(username=username),
        status=status,
    )


LAST_DOCUMENT_OF_IMAGE = (
    'as the last document of the image, this document can not be '
    'disassociated: delete the image instead'
)


def test_delete_association_last_collaborative_document_of_image(client, docs):
    image_id = docs.image1.document_id
    route_id = docs.route1.document_id
    waypoint_id = docs.waypoint1.document_id
    _link(client, route_id, image_id)

    # an orphan image is lost: not even a moderator leaves it alone, unless asking
    response = _unlink(client, route_id, image_id, status=400)
    assert_error(response.json['errors'], 'Bad Request', LAST_DOCUMENT_OF_IMAGE)

    # with another document, it can be unlinked
    _link(client, waypoint_id, image_id)
    _unlink(client, route_id, image_id)
    _unlink(client, waypoint_id, image_id, status=400)
    # also from a collaborative article
    _link(client, docs.article1.document_id, image_id)
    _unlink(client, waypoint_id, image_id)
    _unlink(client, docs.article1.document_id, image_id, status=400)


def test_delete_association_last_outing_or_personal_document_of_image(client, docs):
    image_id = docs.image1.document_id
    outing_id = docs.outing.document_id
    article_id = docs.article2.document_id
    _link(client, outing_id, image_id)

    # whatever the document: an outing, by its user or a moderator
    for username in ('contributor', 'moderator'):
        response = _unlink(client, outing_id, image_id, 400, username)
        assert_error(response.json['errors'], 'Bad Request', LAST_DOCUMENT_OF_IMAGE)

    # a personal article
    _link(client, article_id, image_id)
    _unlink(client, outing_id, image_id)
    response = _unlink(client, article_id, image_id, status=400)
    assert_error(response.json['errors'], 'Bad Request', LAST_DOCUMENT_OF_IMAGE)


def test_delete_association_last_document_of_image_allow_orphan(client, docs):
    image_id = docs.image1.document_id
    outing_id = docs.outing.document_id
    _link(client, outing_id, image_id)

    # a contributor can not leave the image orphan, even when asking
    response = _unlink(client, outing_id, image_id, 400, 'contributor', True)
    assert_error(response.json['errors'], 'Bad Request', LAST_DOCUMENT_OF_IMAGE)

    # a moderator who asks can: the image goes to the orphan images tab
    _unlink(client, outing_id, image_id, allow_orphan=True)
    image = client.get(f'/images/{image_id}', status=200).json
    assert image['associations']['outings'] == []


def test_delete_association_allow_orphan_keeps_other_checks(client, docs):
    # the last route of the outing still can not be unlinked
    _link(client, docs.route1.document_id, docs.outing.document_id)
    response = _unlink(
        client, docs.route1.document_id, docs.outing.document_id, 400, allow_orphan=True
    )
    assert_error(
        response.json['errors'],
        'Bad Request',
        'as the last route of the outing, this route can not be disassociated',
    )


def test_delete_association_image_of_image(client, session, user_ids, docs):
    from c2corg_api.models.image import Image
    from c2corg_api.views.document import create_new_version

    image2 = Image(filename='image2.jpg', image_type='collaborative')
    session.add(image2)
    session.flush()
    create_new_version(image2, user_ids['moderator'])
    image_id = docs.image1.document_id
    _link(client, image_id, image2.document_id)
    _link(client, docs.route1.document_id, image2.document_id)

    # image2 keeps the route, image1 had only image2
    response = _unlink(client, image_id, image2.document_id, status=400)
    assert_error(response.json['errors'], 'Bad Request', LAST_DOCUMENT_OF_IMAGE)
    _link(client, docs.route2.document_id, image_id)
    _unlink(client, image_id, image2.document_id)


def test_update_image_last_document(client, docs):
    image_id = docs.image1.document_id
    _link(client, docs.route1.document_id, image_id)
    image = client.get(f'/images/{image_id}', status=200).json
    document = {
        'document_id': image_id,
        'version': image['version'],
        'filename': image['filename'],
        'image_type': 'collaborative',
        'locales': image['locales'],
        'associations': {'routes': []},
    }

    response = client.put_json(
        f'/images/{image_id}',
        {'message': 'Unlink', 'document': document},
        headers=auth_headers(username='moderator'),
        status=400,
    )

    assert_error(response.json['errors'], 'Bad Request', LAST_DOCUMENT_OF_IMAGE)


@pytest.fixture
def accesses(session):
    """Two access waypoints, with different public transportation ratings."""
    good, poor = (
        Waypoint(
            waypoint_type='access', elevation=500, public_transportation_rating=rating
        )
        for rating in ('good service', 'poor service')
    )
    session.add_all([good, poor])
    session.flush()
    return good, poor


def _pt_rating_of(session, route):
    session.refresh(route)
    return route.public_transportation_rating


def test_link_access_updates_route_pt_rating(client, session, docs, accesses):
    good, poor = accesses
    route_id = docs.route1.document_id
    docs.route1.route_types = ['return_same_way']
    session.flush()

    # another type of waypoint changes nothing
    _link(client, docs.waypoint1.document_id, route_id)
    assert _pt_rating_of(session, docs.route1) is None

    _link(client, poor.document_id, route_id)
    assert _pt_rating_of(session, docs.route1) == 'poor service'

    # the best of the accesses of a return trip
    _link(client, good.document_id, route_id)
    assert _pt_rating_of(session, docs.route1) == 'good service'

    # the other routes keep theirs
    assert _pt_rating_of(session, docs.route2) is None


def test_unlink_access_updates_route_pt_rating(client, session, docs, accesses):
    good, poor = accesses
    route_id = docs.route1.document_id
    docs.route1.route_types = ['return_same_way']
    session.flush()
    for waypoint in (docs.waypoint1, good, poor):
        _link(client, waypoint.document_id, route_id)
    assert _pt_rating_of(session, docs.route1) == 'good service'

    _unlink(client, good.document_id, route_id)
    assert _pt_rating_of(session, docs.route1) == 'poor service'

    # the ends given the other way round
    _unlink(client, route_id, poor.document_id)
    assert _pt_rating_of(session, docs.route1) == 'unknown service'


def test_link_access_to_waypoint_updates_no_route(client, session, docs, accesses):
    good, _ = accesses
    docs.route1.public_transportation_rating = 'no service'
    session.flush()

    _link(client, good.document_id, docs.waypoint1.document_id)

    assert _pt_rating_of(session, docs.route1) == 'no service'


def test_link_accesses_at_the_same_place_to_a_traverse(client, session, docs):
    docs.route1.route_types = ['traverse']
    accesses = [
        Waypoint(
            waypoint_type='access',
            elevation=500,
            public_transportation_rating='good service',
            geometry=DocumentGeometry(geom='SRID=3857;POINT(635956 5723604)'),
        )
        for _ in range(3)
    ]
    session.add_all(accesses)
    session.flush()

    for access in accesses:
        _link(client, access.document_id, docs.route1.document_id)

    assert _pt_rating_of(session, docs.route1) == 'good service'
