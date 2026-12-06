import datetime
from unittest.mock import Mock, call, patch

import pytest

from c2corg_api.emails.email_service import EmailLocalizator
from c2corg_api.jobs import configure_scheduler_from_config
from c2corg_api.jobs.participant_notifications import notify_added_participants
from c2corg_api.models.association import Association
from c2corg_api.models.common.attributes import default_langs
from c2corg_api.models.document_topic import DocumentTopic
from c2corg_api.models.outing import OUTING_TYPE, Outing, OutingLocale
from c2corg_api.models.participant_notification import (
    PARTICIPANT_NOTIFICATION_DELAY,
)
from c2corg_api.models.participant_notification import (
    ParticipantNotification as Notification,
)
from c2corg_api.models.route import Route
from c2corg_api.models.user import User
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.models.xreport import XREPORT_TYPE, Xreport, XreportLocale
from c2corg_api.security.discourse_client import (
    get_discourse_client,
    set_discourse_client,
)
from c2corg_api.tests import auth_headers, send_json
from c2corg_api.views.document import create_new_version

# the line saying they will be notified of the comments, in French
COMMENT = 'Vous recevrez une notification du forum'
LATER = PARTICIPANT_NOTIFICATION_DELAY + datetime.timedelta(seconds=1)


def later():
    return datetime.datetime.now(datetime.UTC) + LATER


@pytest.fixture(autouse=True)
def send_email():
    with patch('c2corg_api.emails.email_service.EmailService._send_email') as mock:
        yield mock


@pytest.fixture(autouse=True)
def discourse(settings):
    """Mock the Discourse client; restore the real one after the test."""
    original = get_discourse_client(settings)
    mock = Mock(enabled=True)
    set_discourse_client(mock)
    yield mock
    set_discourse_client(original)


@pytest.fixture
def outing(session, user_ids):
    outing = Outing(
        activities=['skitouring'],
        date_start=datetime.date(2016, 1, 1),
        date_end=datetime.date(2016, 1, 2),
        locales=[
            OutingLocale(lang='fr', title='Mont Blanc'),
            OutingLocale(lang='en', title='Mont Blanc (en)'),
        ],
    )
    session.add(outing)
    session.flush()
    create_new_version(outing, user_ids['contributor'])
    session.add(
        Association(
            parent_document_id=user_ids['contributor'],
            parent_document_type=USERPROFILE_TYPE,
            child_document_id=outing.document_id,
            child_document_type=OUTING_TYPE,
        )
    )
    session.flush()
    return outing


@pytest.fixture
def xreport(session, user_ids):
    # created by contributor, who may then change its associations
    xreport = Xreport(
        event_activity='skitouring',
        date=datetime.date(2016, 1, 1),
        locales=[
            XreportLocale(lang='fr', title='Chute de séracs'),
            XreportLocale(lang='en', title='Serac fall'),
        ],
    )
    session.add(xreport)
    session.flush()
    create_new_version(xreport, user_ids['contributor'])
    session.add(
        Association(
            parent_document_id=user_ids['contributor'],
            parent_document_type=USERPROFILE_TYPE,
            child_document_id=xreport.document_id,
            child_document_type=XREPORT_TYPE,
        )
    )
    session.flush()
    return xreport


def association_body(user_id, document):
    return {'parent_document_id': user_id, 'child_document_id': document.document_id}


def add_topic(session, outing, lang, topic_id):
    locale = next(locale for locale in outing.locales if locale.lang == lang)
    session.add(DocumentTopic(document_locale_id=locale.id, topic_id=topic_id))
    session.flush()


def notifications(session):
    return [(n.user_id, n.document_id, n.added_by) for n in session.query(Notification)]


def test_new_outing_emails_the_other_participants(
    client, session, user_ids, send_email, settings
):
    route = Route(activities=['skitouring'])
    session.add(route)
    session.flush()
    body = {
        'activities': ['skitouring'],
        'date_start': '2016-01-01',
        'date_end': '2016-01-01',
        'locales': [{'lang': 'en', 'title': 'Some nice loop'}],
        'associations': {
            'routes': [{'document_id': route.document_id}],
            'users': [
                {'document_id': user_ids['contributor']},
                {'document_id': user_ids['contributor2']},
            ],
        },
    }
    headers = auth_headers(username='contributor')
    res = send_json(client, 'post', '/outings', body, headers=headers)
    outing_id = res.json['document_id']

    # the author added themselves too: a row (the comments to watch), no email
    assert sorted(notifications(session)) == sorted(
        [
            (user_ids['contributor'], outing_id, user_ids['contributor']),
            (user_ids['contributor2'], outing_id, user_ids['contributor']),
        ]
    )

    # not before the delay
    assert notify_added_participants(settings) == 0
    send_email.assert_not_called()

    assert notify_added_participants(settings, now=later()) == 1
    send_email.assert_called_once()
    address = send_email.call_args.args[0]
    subject = send_email.call_args.kwargs['subject']
    text = send_email.call_args.kwargs['body']
    assert address == 'contributor2@camptocamp.org'
    # contributor2 reads French (the default language of the users)
    assert subject == 'Vous avez été ajouté(e) à la sortie « Some nice loop »'
    assert 'Contributor vous a ajouté(e)' in text
    assert '(2016-01-01)' in text
    assert f'{settings["ui.url"]}/outings/{outing_id}\n' in text
    assert notifications(session) == []

    # sent once
    assert notify_added_participants(settings, now=later()) == 0
    assert send_email.call_count == 1


def test_added_to_an_outing(client, session, user_ids, outing, send_email, settings):
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notifications(session) == [
        (user_ids['contributor2'], outing.document_id, user_ids['contributor'])
    ]
    session.get(User, user_ids['contributor2']).lang = 'en'
    session.flush()

    assert notify_added_participants(settings, now=later()) == 1
    subject = send_email.call_args.kwargs['subject']
    text = send_email.call_args.kwargs['body']
    # in the language of the user, with the title in it
    assert subject == 'You were added to the outing "Mont Blanc (en)"'
    assert 'Contributor added you to the outing "Mont Blanc (en)"' in text
    assert '(2016-01-01 - 2016-01-02)' in text


def test_removed_before_the_delay(
    client, session, user_ids, outing, send_email, settings
):
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)
    client.delete_json('/associations', body, headers=headers, status=200)

    assert notify_added_participants(settings, now=later()) == 0
    send_email.assert_not_called()
    assert notifications(session) == []


def test_removed_and_added_again_sends_one(
    client, session, user_ids, outing, send_email, settings
):
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)
    client.delete_json('/associations', body, headers=headers, status=200)
    send_json(client, 'post', '/associations', body, headers=headers)
    assert len(notifications(session)) == 2

    # the first is due, not the second: both wait for the second
    _, second = session.query(Notification).order_by(Notification.id)
    second.due_at = later() + datetime.timedelta(minutes=5)
    session.flush()
    assert notify_added_participants(settings, now=later()) == 0
    assert len(notifications(session)) == 2

    # then go together
    now = later() + datetime.timedelta(minutes=6)
    assert notify_added_participants(settings, now=now) == 1
    assert notifications(session) == []


def test_added_by_someone_else_after_adding_oneself(
    client, session, user_ids, outing, send_email, settings
):
    # a moderator adds themselves, removes themselves, then someone else adds
    # them: the email for that last addition is not lost with the first row
    moderator = auth_headers(username='moderator')
    body = association_body(user_ids['moderator'], outing)
    send_json(client, 'post', '/associations', body, headers=moderator)
    client.delete_json('/associations', body, headers=moderator, status=200)
    contributor = auth_headers(username='contributor')
    send_json(client, 'post', '/associations', body, headers=contributor)

    _, second = session.query(Notification).order_by(Notification.id)
    second.due_at = later() + datetime.timedelta(minutes=5)
    session.flush()
    assert notify_added_participants(settings, now=later()) == 0

    now = later() + datetime.timedelta(minutes=6)
    assert notify_added_participants(settings, now=now) == 1
    assert send_email.call_args.args[0] == 'moderator@camptocamp.org'
    assert 'Contributor vous a ajouté(e)' in send_email.call_args.kwargs['body']


def test_adding_oneself_sends_no_email(
    client, session, user_ids, outing, send_email, settings, discourse
):
    add_topic(session, outing, 'fr', 101)
    # a moderator, who may edit an outing they are not in
    headers = auth_headers(username='moderator')
    body = association_body(user_ids['moderator'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notify_added_participants(settings, now=later()) == 0
    send_email.assert_not_called()
    # but they watch its comments
    discourse.watch_topic.assert_called_once_with('moderator', 101)


def test_other_associations_send_nothing(client, session, user_ids):
    article_body = {
        'categories': ['site_info'],
        'activities': ['hiking'],
        'article_type': 'collab',
        'locales': [{'lang': 'en', 'title': 'An article'}],
        'associations': {'users': [{'document_id': user_ids['contributor2']}]},
    }
    headers = auth_headers(username='contributor')
    send_json(client, 'post', '/articles', article_body, headers=headers)
    assert notifications(session) == []


def test_not_validated_or_blocked_users_get_no_email(
    session, user_ids, outing, send_email, settings, discourse
):
    add_topic(session, outing, 'fr', 101)
    for username, attribute, value in (
        ('contributor2', 'email_validated', False),
        ('contributor3', 'blocked', True),
    ):
        user = session.get(User, user_ids[username])
        setattr(user, attribute, value)
        session.add(
            Notification(
                user_id=user.id,
                document_id=outing.document_id,
                added_by=user_ids['contributor'],
                due_at=datetime.datetime.now(datetime.UTC),
            )
        )
        session.add(
            Association(
                parent_document_id=user.id,
                parent_document_type=USERPROFILE_TYPE,
                child_document_id=outing.document_id,
                child_document_type=OUTING_TYPE,
            )
        )
    session.flush()

    assert notify_added_participants(settings, now=later()) == 0
    send_email.assert_not_called()
    assert notifications(session) == []
    # an unvalidated address still watches the comments, a blocked user not
    discourse.watch_topic.assert_called_once_with('contributor2', 101)


def test_a_failed_email_is_not_sent_again(
    client, session, user_ids, outing, send_email, settings
):
    send_email.side_effect = OSError('no SMTP server')
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notify_added_participants(settings, now=later()) == 0
    assert notifications(session) == []


def test_watches_the_existing_comment_topics(
    client, session, user_ids, outing, send_email, settings, discourse
):
    # one topic by language of the outing
    add_topic(session, outing, 'fr', 101)
    add_topic(session, outing, 'en', 102)
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    # not before the delay
    notify_added_participants(settings)
    discourse.watch_topic.assert_not_called()

    assert notify_added_participants(settings, now=later()) == 1
    assert COMMENT in send_email.call_args.kwargs['body']
    assert discourse.watch_topic.call_args_list == [
        call('contributor2', 101),
        call('contributor2', 102),
    ]


def test_no_topic_no_watching(
    client, user_ids, outing, send_email, settings, discourse
):
    # the participants watch it when it is created (views.forum)
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notify_added_participants(settings, now=later()) == 1
    discourse.watch_topic.assert_not_called()
    assert COMMENT not in send_email.call_args.kwargs['body']


def test_removed_before_the_delay_watches_nothing(
    client, session, user_ids, outing, settings, discourse
):
    add_topic(session, outing, 'fr', 101)
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)
    client.delete_json('/associations', body, headers=headers, status=200)

    notify_added_participants(settings, now=later())
    discourse.watch_topic.assert_not_called()


def test_a_failed_watching_still_sends_the_email(
    client, session, user_ids, outing, send_email, settings, discourse
):
    add_topic(session, outing, 'fr', 101)
    add_topic(session, outing, 'en', 102)
    discourse.watch_topic.side_effect = OSError('forum down')
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notify_added_participants(settings, now=later()) == 1
    # tried for each topic
    assert discourse.watch_topic.call_count == 2
    # watching none: the email does not say they will be notified
    assert COMMENT not in send_email.call_args.kwargs['body']


def test_watching_some_topics_only_says_nothing(
    client, session, user_ids, outing, send_email, settings, discourse
):
    add_topic(session, outing, 'fr', 101)
    add_topic(session, outing, 'en', 102)
    discourse.watch_topic.side_effect = [None, OSError('forum down')]
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notify_added_participants(settings, now=later()) == 1
    # not all the comments are notified: the email does not promise it
    assert COMMENT not in send_email.call_args.kwargs['body']


def test_forum_disabled_still_sends_the_email(
    client, session, user_ids, outing, send_email, settings, discourse
):
    add_topic(session, outing, 'fr', 101)
    discourse.enabled = False
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notify_added_participants(settings, now=later()) == 1
    discourse.watch_topic.assert_not_called()
    assert COMMENT not in send_email.call_args.kwargs['body']


def test_new_xreport_emails_the_other_users(
    client, session, user_ids, send_email, settings
):
    body = {
        'event_activity': 'skitouring',
        'locales': [{'lang': 'en', 'title': 'Serac fall'}],
        'associations': {
            'users': [
                {'document_id': user_ids['contributor']},
                {'document_id': user_ids['contributor2']},
            ],
        },
    }
    headers = auth_headers(username='contributor')
    res = send_json(client, 'post', '/xreports', body, headers=headers)
    xreport_id = res.json['document_id']

    assert sorted(notifications(session)) == sorted(
        [
            (user_ids['contributor'], xreport_id, user_ids['contributor']),
            (user_ids['contributor2'], xreport_id, user_ids['contributor']),
        ]
    )
    assert notify_added_participants(settings) == 0

    assert notify_added_participants(settings, now=later()) == 1
    send_email.assert_called_once()
    address = send_email.call_args.args[0]
    subject = send_email.call_args.kwargs['subject']
    text = send_email.call_args.kwargs['body']
    assert address == 'contributor2@camptocamp.org'
    assert subject == "Vous avez été ajouté(e) au rapport d'incident « Serac fall »"
    assert "Contributor vous a ajouté(e) au rapport d'incident" in text
    assert f'{settings["ui.url"]}/xreports/{xreport_id}\n' in text
    assert notifications(session) == []


def test_added_to_an_xreport(
    client, session, user_ids, xreport, send_email, settings, discourse
):
    add_topic(session, xreport, 'fr', 201)
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], xreport)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert notifications(session) == [
        (user_ids['contributor2'], xreport.document_id, user_ids['contributor'])
    ]
    session.get(User, user_ids['contributor2']).lang = 'en'
    session.flush()

    assert notify_added_participants(settings, now=later()) == 1
    subject = send_email.call_args.kwargs['subject']
    text = send_email.call_args.kwargs['body']
    assert subject == 'You were added to the incident report "Serac fall"'
    assert 'Contributor added you to the incident / accident report' in text
    assert f'{settings["ui.url"]}/xreports/{xreport.document_id}\n' in text
    # it watches the comments of the xreport, and the email says so
    discourse.watch_topic.assert_called_once_with('contributor2', 201)
    assert 'You will get a forum notification' in text


def test_removed_from_an_xreport_before_the_delay(
    client, session, user_ids, xreport, send_email, settings
):
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], xreport)
    send_json(client, 'post', '/associations', body, headers=headers)
    client.delete_json('/associations', body, headers=headers, status=200)

    assert notify_added_participants(settings, now=later()) == 0
    send_email.assert_not_called()
    assert notifications(session) == []


def test_the_scheduler_runs_the_job(settings):
    with patch('c2corg_api.jobs.BackgroundScheduler') as scheduler:
        configure_scheduler_from_config(settings)
    ids = [call.kwargs['id'] for call in scheduler.return_value.add_job.call_args_list]
    assert 'notify_added_participants' in ids


@pytest.mark.parametrize('watching', [False, True])
@pytest.mark.parametrize(
    ('template', 'values'),
    [
        (
            'outing_participant',
            {'name': 'N', 'title': 'T', 'date': 'D', 'url': 'http://u'},
        ),
        # an xreport may have no date
        ('xreport_participant', {'name': 'N', 'title': 'T', 'url': 'http://u'}),
    ],
)
def test_templates(email_service, send_email, watching, template, values):
    localizator = EmailLocalizator()
    for lang in default_langs:
        email_service.send_participant(
            'a@b', lang, template, values, watching=watching
        )
        subject = send_email.call_args.kwargs['subject']
        text = send_email.call_args.kwargs['body']
        assert '\n' not in subject
        assert 'T' in subject
        assert '%' not in text
        for value in values.values():
            assert value in text, lang
        line = localizator.get_translation(lang, f'{template}_comments')
        assert '\n' not in line
        if watching:
            assert f'\nhttp://u\n\n{line}\n\n' in text, lang
        else:
            assert line not in text, lang
            # no empty lines in a row
            assert '\nhttp://u\n\n' in text and '\n\n\n' not in text, lang
