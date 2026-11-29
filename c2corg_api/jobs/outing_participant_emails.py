"""The emails telling users that someone added them to an outing.

The association writes an `OutingParticipantNotification`, due a minute later
(`schedule_participant_email`); this job sends the due ones whose association
still exists, in the language of the user added, then deletes them. Several
for the same user and outing (removed and added again) send one email.
"""

import datetime
import logging

from sqlalchemy import exists, tuple_

from c2corg_api.emails.email_service import get_email_service_from_settings
from c2corg_api.models import DBSession, commit_or_rollback
from c2corg_api.models.association import Association
from c2corg_api.models.outing import Outing
from c2corg_api.models.outing_participant_notification import (
    OutingParticipantNotification as Notification,
)
from c2corg_api.models.user import User
from c2corg_api.views import get_best_locale

log = logging.getLogger(__name__)


def outing_url(settings, outing_id):
    return '{}/outings/{}'.format(settings['ui.url'].rstrip('/'), outing_id)


def outing_title(outing, lang):
    """Return the title of the outing in the language of the user, or another."""
    locales = {locale.lang: locale for locale in outing.locales}
    locale = get_best_locale(locales, lang)
    return locale.title if locale is not None else ''


def send_participant_emails(settings, now=None):
    """Send the due emails to the users added to an outing; return how many."""
    now = now or datetime.datetime.now(datetime.UTC)
    sent = 0
    try:
        with commit_or_rollback(DBSession):
            # SKIP LOCKED: rows another run is sending are left to it
            due = (
                DBSession.query(Notification)
                .filter(Notification.due_at <= now)
                .order_by(Notification.id)
                .with_for_update(skip_locked=True)
                .all()
            )
            pairs = {}
            for notification in due:
                pairs.setdefault(
                    (notification.user_id, notification.outing_id), notification
                )
            # with the rows of the same pairs not due yet (added again since)
            if pairs:
                DBSession.query(Notification).filter(
                    tuple_(Notification.user_id, Notification.outing_id).in_(
                        list(pairs)
                    )
                ).delete(synchronize_session=False)
            emails = [
                email
                for notification in pairs.values()
                if (email := _email(notification, settings)) is not None
            ]
        # once the rows are deleted: an email is never sent twice, at worst lost
        service = get_email_service_from_settings(settings)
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
    finally:
        DBSession.remove()
    if sent:
        log.info('Sent %d emails to users added to an outing', sent)
    return sent


def _email(notification, settings):
    """Return the email of a notification, or None if it is not to send."""
    still_associated = DBSession.query(
        exists().where(
            Association.parent_document_id == notification.user_id,
            Association.child_document_id == notification.outing_id,
        )
    ).scalar()
    if not still_associated:
        return None
    user = DBSession.get(User, notification.user_id)
    adder = DBSession.get(User, notification.added_by)
    outing = DBSession.get(Outing, notification.outing_id)
    if user is None or adder is None or outing is None:
        return None
    # a merged outing: its associations went to the target, and are not
    # found above; a deleted one: its rows went with it
    if not user.email_validated or not user.email or user.blocked:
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


def _dates(outing):
    start = outing.date_start.isoformat()
    if outing.date_end and outing.date_end != outing.date_start:
        return f'{start} - {outing.date_end.isoformat()}'
    return start
