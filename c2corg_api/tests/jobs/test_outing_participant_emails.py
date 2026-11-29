import datetime
from unittest.mock import patch

import pytest

from c2corg_api.emails.email_service import EmailLocalizator
from c2corg_api.jobs import configure_scheduler_from_config
from c2corg_api.jobs.outing_participant_emails import send_participant_emails
from c2corg_api.models.association import Association
from c2corg_api.models.common.attributes import default_langs
from c2corg_api.models.outing import OUTING_TYPE, Outing, OutingLocale
from c2corg_api.models.outing_participant_notification import (
    PARTICIPANT_EMAIL_DELAY,
)
from c2corg_api.models.outing_participant_notification import (
    OutingParticipantNotification as Notification,
)
from c2corg_api.models.route import Route
from c2corg_api.models.user import User
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.tests import auth_headers, send_json
from c2corg_api.views.document import create_new_version

LATER = PARTICIPANT_EMAIL_DELAY + datetime.timedelta(seconds=1)


def later():
    return datetime.datetime.now(datetime.UTC) + LATER


@pytest.fixture(autouse=True)
def send_email():
    with patch('c2corg_api.emails.email_service.EmailService._send_email') as mock:
        yield mock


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


def association_body(user_id, outing):
    return {'parent_document_id': user_id, 'child_document_id': outing.document_id}


def notifications(session):
    return [(n.user_id, n.outing_id, n.added_by) for n in session.query(Notification)]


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

    # the author added themselves: no email for them
    assert notifications(session) == [
        (user_ids['contributor2'], outing_id, user_ids['contributor'])
    ]

    # not before the delay
    assert send_participant_emails(settings) == 0
    send_email.assert_not_called()

    assert send_participant_emails(settings, now=later()) == 1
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
    assert send_participant_emails(settings, now=later()) == 0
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

    assert send_participant_emails(settings, now=later()) == 1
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

    assert send_participant_emails(settings, now=later()) == 0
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

    # the second is not due yet when the first goes: it goes with it
    _, second = session.query(Notification).order_by(Notification.id)
    second.due_at = later() + datetime.timedelta(minutes=5)
    session.flush()
    assert send_participant_emails(settings, now=later()) == 1
    assert notifications(session) == []


def test_adding_oneself_sends_nothing(client, session, user_ids, outing):
    # a moderator, who may edit an outing they are not in
    headers = auth_headers(username='moderator')
    body = association_body(user_ids['moderator'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)
    assert notifications(session) == []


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


def test_not_validated_or_blocked_users_get_nothing(
    session, user_ids, outing, send_email, settings
):
    for username, attribute, value in (
        ('contributor2', 'email_validated', False),
        ('contributor3', 'blocked', True),
    ):
        user = session.get(User, user_ids[username])
        setattr(user, attribute, value)
        session.add(
            Notification(
                user_id=user.id,
                outing_id=outing.document_id,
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

    assert send_participant_emails(settings, now=later()) == 0
    send_email.assert_not_called()
    assert notifications(session) == []


def test_a_failed_email_is_not_sent_again(
    client, session, user_ids, outing, send_email, settings
):
    send_email.side_effect = OSError('no SMTP server')
    headers = auth_headers(username='contributor')
    body = association_body(user_ids['contributor2'], outing)
    send_json(client, 'post', '/associations', body, headers=headers)

    assert send_participant_emails(settings, now=later()) == 0
    assert notifications(session) == []


def test_the_scheduler_runs_the_job(settings):
    with patch('c2corg_api.jobs.BackgroundScheduler') as scheduler:
        configure_scheduler_from_config(settings)
    ids = [call.kwargs['id'] for call in scheduler.return_value.add_job.call_args_list]
    assert 'send_participant_emails' in ids


def test_templates():
    values = {'name': 'N', 'title': 'T', 'date': 'D', 'url': 'http://u'}
    localizator = EmailLocalizator()
    for lang in default_langs:
        subject = localizator.get_translation(lang, 'outing_participant_subject')
        body = localizator.get_translation(lang, 'outing_participant_body')
        assert '\n' not in subject
        assert 'T' in subject % values
        text = body % values
        assert '%' not in text
        for value in values.values():
            assert value in text, lang
        assert '\nhttp://u\n' in text, lang
