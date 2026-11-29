import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer

from c2corg_api.models import Base, DBSession, schema, users_schema
from c2corg_api.models.common.document_types import OUTING_TYPE, USERPROFILE_TYPE


class OutingParticipantNotification(Base):
    """A user added to an outing, to tell about it.

    Written with the association, and handled by the job
    `jobs.outing_participants` once `due_at` is past, if the association still
    exists (one removed meanwhile, a mistake, does nothing): the user watches
    the comment topics of the outing, and gets an email if someone else added
    them. Deleted once handled. The rows of a deleted user or outing go with
    them.
    """

    __tablename__ = 'outing_participant_notifications'

    id = Column(Integer, primary_key=True)
    # the user added (the id of their profile document)
    user_id = Column(
        Integer,
        ForeignKey(users_schema + '.user.id', ondelete='CASCADE'),
        nullable=False,
    )
    outing_id = Column(
        Integer,
        ForeignKey(schema + '.documents.document_id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    added_by = Column(
        Integer,
        ForeignKey(users_schema + '.user.id', ondelete='CASCADE'),
        nullable=False,
    )
    due_at = Column(DateTime(timezone=True), nullable=False, index=True)


# the delay before telling the user, to leave time to remove an association
# made by mistake
PARTICIPANT_NOTIFICATION_DELAY = datetime.timedelta(minutes=1)


def schedule_participant_notification(association, user_id):
    """Plan to tell a user that they were added to an outing."""
    # association: a new one, user -> outing; user_id: who made it, maybe the
    # user themselves (no email then, only the comments to watch)
    if (
        association.parent_document_type != USERPROFILE_TYPE
        or association.child_document_type != OUTING_TYPE
    ):
        return
    DBSession.add(
        OutingParticipantNotification(
            user_id=association.parent_document_id,
            outing_id=association.child_document_id,
            added_by=user_id,
            due_at=datetime.datetime.now(datetime.UTC) + PARTICIPANT_NOTIFICATION_DELAY,
        )
    )
