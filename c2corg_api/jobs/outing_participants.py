"""What tells the users added to an outing about it.

The association writes an `OutingParticipantNotification`, due a minute later
(`schedule_participant_notification`). Once due, if the association still
exists (one removed meanwhile, a mistake, does nothing), this job:

- makes the user watch the comment topics the outing already has, as the
  participants are when its first topic is created (views.forum): notified
  of each new comment;
- emails them, in their language, if someone else added them (saying they
  will be notified of the comments if they now watch a topic).

Then it deletes the rows. Several for the same user and outing (removed and
added again) do it once, once the last addition is due, as it says (an email
only if someone else made it).
"""

import datetime
import logging

from sqlalchemy import exists, tuple_

from c2corg_api.emails.email_service import get_email_service_from_settings
from c2corg_api.models import DBSession, commit_or_rollback
from c2corg_api.models.association import Association
from c2corg_api.models.document import DocumentLocale
from c2corg_api.models.document_topic import DocumentTopic
from c2corg_api.models.outing import Outing
from c2corg_api.models.outing_participant_notification import (
    OutingParticipantNotification as Notification,
)
from c2corg_api.models.user import User
from c2corg_api.security.discourse_client import get_discourse_client
from c2corg_api.views import get_best_locale

log = logging.getLogger(__name__)


def outing_url(settings, outing_id):
    return '{}/outings/{}'.format(settings['ui.url'].rstrip('/'), outing_id)


def outing_title(outing, lang):
    """Return the title of the outing in the language of the user, or another."""
    locales = {locale.lang: locale for locale in outing.locales}
    locale = get_best_locale(locales, lang)
    return locale.title if locale is not None else ''


def notify_added_participants(settings, now=None):
    """Tell the users added to an outing (the due ones); return the emails sent."""
    now = now or datetime.datetime.now(datetime.UTC)
    try:
        with commit_or_rollback(DBSession):
            # SKIP LOCKED: rows another run is handling are left to it
            due = (
                DBSession.query(Notification)
                .filter(Notification.due_at <= now)
                .order_by(Notification.id)
                .with_for_update(skip_locked=True)
                .all()
            )
            pairs = _last_additions(due, now)
            if pairs:
                DBSession.query(Notification).filter(
                    tuple_(Notification.user_id, Notification.outing_id).in_(
                        list(pairs)
                    )
                ).delete(synchronize_session=False)
            todo = [
                item
                for notification in pairs.values()
                if (item := _todo(notification, settings)) is not None
            ]
        # once the rows are deleted: never done twice, at worst not done
        _watch_topics(settings, todo)
        sent = _send_emails(settings, todo)
    finally:
        DBSession.remove()
    return sent


def _last_additions(due, now):
    """Return the last row of each pair of the due rows, if due too."""
    # {(user_id, outing_id): row}; a pair added again since (a row not due
    # yet) waits for it: it may still be a mistake, or made by someone else
    keys = {(n.user_id, n.outing_id) for n in due}
    if not keys:
        return {}
    rows = (
        DBSession.query(Notification)
        .filter(tuple_(Notification.user_id, Notification.outing_id).in_(keys))
        .order_by(Notification.id)
        .with_for_update(skip_locked=True)
        .all()
    )
    last = {(n.user_id, n.outing_id): n for n in rows}
    return {pair: n for pair, n in last.items() if n.due_at <= now}


def _todo(notification, settings):
    """Return what to do for a notification, or None if nothing."""
    still_associated = DBSession.query(
        exists().where(
            Association.parent_document_id == notification.user_id,
            Association.child_document_id == notification.outing_id,
        )
    ).scalar()
    if not still_associated:
        return None
    user = DBSession.get(User, notification.user_id)
    outing = DBSession.get(Outing, notification.outing_id)
    # a merged outing: its associations went to the target, and are not
    # found above; a deleted one: its rows went with it
    if user is None or outing is None or user.blocked:
        return None
    topic_ids = [
        topic_id
        for (topic_id,) in DBSession.query(DocumentTopic.topic_id)
        .join(DocumentLocale, DocumentTopic.document_locale_id == DocumentLocale.id)
        .filter(DocumentLocale.document_id == outing.document_id)
        .order_by(DocumentTopic.topic_id)
    ]
    return {
        'user_id': user.id,
        'outing_id': outing.document_id,
        'forum_username': user.forum_username,
        'topic_ids': topic_ids,
        'email': _email(notification, user, outing, settings),
    }


def _email(notification, user, outing, settings):
    """Return the email to send, or None: added by themselves, no address."""
    if notification.added_by == user.id:
        return None
    if not user.email_validated or not user.email:
        return None
    adder = DBSession.get(User, notification.added_by)
    if adder is None:
        return None
    return {
        'address': user.email,
        'lang': user.lang,
        'user_id': user.id,
        'outing_id': outing.document_id,
        'values': {
            'name': adder.name,
            'title': outing_title(outing, user.lang),
            'date': _dates(outing),
            'url': outing_url(settings, outing.document_id),
        },
    }


def _watch_topics(settings, todo):
    """Make the users watch the comment topics their outing already has."""
    # item['watching']: all are watched (the email says the comments are
    # notified)
    if not any(item['topic_ids'] for item in todo):
        return
    client = get_discourse_client(settings)
    if not client.enabled:
        return
    for item in todo:
        watched = 0
        for topic_id in item['topic_ids']:
            try:
                client.watch_topic(item['forum_username'], topic_id)
                watched += 1
            except Exception:
                # e.g. a user who never went to the forum
                log.warning(
                    'Watching by forum user %s of topic %d failed',
                    item['forum_username'],
                    topic_id,
                    exc_info=True,
                )
        item['watching'] = bool(item['topic_ids']) and watched == len(item['topic_ids'])


def _send_emails(settings, todo):
    """Send the emails; return how many were sent."""
    emails = [
        {**item['email'], 'watching': item.get('watching', False)}
        for item in todo
        if item['email'] is not None
    ]
    if not emails:
        return 0
    service = get_email_service_from_settings(settings)
    sent = 0
    for email in emails:
        try:
            service.send_outing_participant(**email)
            sent += 1
        except Exception:
            log.exception(
                'Sending the email of the outing %d to %d failed',
                email['outing_id'],
                email['user_id'],
            )
    if sent:
        log.info('Sent %d emails to users added to an outing', sent)
    return sent


def _dates(outing):
    start = outing.date_start.isoformat()
    if outing.date_end and outing.date_end != outing.date_start:
        return f'{start} - {outing.date_end.isoformat()}'
    return start
