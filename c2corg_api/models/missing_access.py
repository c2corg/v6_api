"""The routes and huts a moderator told need no access."""

from sqlalchemy.sql.functions import func
from sqlalchemy.sql.schema import Column, ForeignKey
from sqlalchemy.sql.sqltypes import DateTime, Integer, String

from c2corg_api.models import Base, schema, users_schema

REASON_MAX_LENGTH = 250


class DismissedMissingAccess(Base):
    """A document without access listed no more (see views.missing_access)."""

    # The rows go with the documents (ON DELETE CASCADE), the soft delete keeps
    # them (views.document_trash).

    __tablename__ = 'dismissed_missing_accesses'
    __table_args__ = {'schema': schema}

    document_id = Column(
        Integer,
        ForeignKey(schema + '.documents.document_id', ondelete='CASCADE'),
        primary_key=True,
        autoincrement=False,
    )

    # why, in the words of the moderator
    reason = Column(String(REASON_MAX_LENGTH))

    dismissed_by = Column(
        Integer, ForeignKey(users_schema + '.user.id', ondelete='SET NULL')
    )

    dismissed_at = Column(
        DateTime(timezone=True),
        default=func.now(),
        server_default=func.now(),
        nullable=False,
    )
