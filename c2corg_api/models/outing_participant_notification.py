import datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer

from c2corg_api.models import Base, DBSession, schema, users_schema
from c2corg_api.models.common.document_types import OUTING_TYPE, USERPROFILE_TYPE


class OutingParticipantNotification(Base):
    """An email to send to a user added to an outing by someone else.

    Written with the association, and sent by the job
    `jobs.outing_participant_emails` once `due_at` is past, if the association
    still exists: an association removed meanwhile (a mistake) sends nothing.
    Deleted once sent. The rows of a deleted user or outing go with them.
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


# the delay before the email, to leave time to remove an association made by
# mistake
PARTICIPANT_EMAIL_DELAY = datetime.timedelta(minutes=1)


def schedule_participant_email(association, user_id):
    """Plan the email to a user added to an outing (by someone else)."""
    # association: a new one, user -> outing; user_id: who made it
    if (
        association.parent_document_type != USERPROFILE_TYPE
        or association.child_document_type != OUTING_TYPE
        or association.parent_document_id == user_id
    ):
        return
    DBSession.add(
        OutingParticipantNotification(
            user_id=association.parent_document_id,
            outing_id=association.child_document_id,
            added_by=user_id,
            due_at=datetime.datetime.now(datetime.UTC) + PARTICIPANT_EMAIL_DELAY,
        )
    )
