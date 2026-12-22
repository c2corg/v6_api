from datetime import UTC, datetime, timedelta

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import backref, relationship
from sqlalchemy.sql.expression import and_, asc, over
from sqlalchemy.sql.functions import func

from c2corg_api.models import Base, DBSession, schema, users_schema
from c2corg_api.models.document import (
    ArchiveDocument,
    ArchiveDocumentGeometry,
    ArchiveDocumentLocale,
    Document,
)
from c2corg_api.models.user import User


class HistoryMetaData(Base):
    __tablename__ = 'history_metadata'

    id = Column(Integer, primary_key=True)
    user_id = Column(
        Integer, ForeignKey(users_schema + '.user.id'), nullable=False, index=True
    )
    user = relationship(User, primaryjoin=user_id == User.id, viewonly=True)
    comment = Column(String(200))
    written_at = Column(
        DateTime(timezone=True), default=func.now(), nullable=False, index=True
    )


class DocumentVersion(Base):
    __tablename__ = 'documents_versions'

    id = Column(Integer, primary_key=True)
    document_id = Column(
        Integer,
        ForeignKey(schema + '.documents.document_id'),
        nullable=False,
        index=True,
    )
    document = relationship(
        Document,
        primaryjoin=document_id == Document.document_id,
        backref=backref('versions', viewonly=True, order_by=id),
        sync_backref=False,
    )

    lang = Column(String(2), ForeignKey(schema + '.langs.lang'), nullable=False)

    # The archive foreign keys are indexed: deleting a document deletes its
    # archive rows, and each deleted row is checked against this table.
    document_archive_id = Column(
        Integer,
        ForeignKey(schema + '.documents_archives.id'),
        nullable=False,
        index=True,
    )
    document_archive = relationship(
        ArchiveDocument, primaryjoin=document_archive_id == ArchiveDocument.id
    )

    document_locales_archive_id = Column(
        Integer,
        ForeignKey(schema + '.documents_locales_archives.id'),
        nullable=False,
        index=True,
    )
    document_locales_archive = relationship(
        ArchiveDocumentLocale,
        primaryjoin=document_locales_archive_id == ArchiveDocumentLocale.id,
    )

    document_geometry_archive_id = Column(
        Integer, ForeignKey(schema + '.documents_geometries_archives.id'), index=True
    )
    document_geometry_archive = relationship(
        ArchiveDocumentGeometry,
        primaryjoin=document_geometry_archive_id == ArchiveDocumentGeometry.id,
    )

    history_metadata_id = Column(
        Integer, ForeignKey(schema + '.history_metadata.id'), nullable=False, index=True
    )
    history_metadata = relationship(
        HistoryMetaData, primaryjoin=history_metadata_id == HistoryMetaData.id
    )

    masked = Column(Boolean, nullable=False, server_default='false', default=False)


# The document changes in some languages (GET /documents/changes?l=...),
# newest first: the changes of a rare language are found without walking the
# whole history back.
Index(
    'ix_guidebook_documents_versions_lang_history_metadata_id',
    DocumentVersion.__table__.c.lang,
    DocumentVersion.__table__.c.history_metadata_id,
)


def get_creators(document_ids):
    """Get the creator for the list of given document ids."""
    t = (
        DBSession.query(
            ArchiveDocument.document_id.label('document_id'),
            User.id.label('user_id'),
            User.name.label('name'),
            HistoryMetaData.written_at.label('written_at'),
            over(
                func.rank(),
                partition_by=ArchiveDocument.document_id,
                order_by=HistoryMetaData.id,
            ).label('rank'),
        )
        .select_from(ArchiveDocument)
        .join(
            DocumentVersion,
            and_(
                ArchiveDocument.document_id == DocumentVersion.document_id,
                ArchiveDocument.version == 1,
            ),
        )
        .join(
            HistoryMetaData, DocumentVersion.history_metadata_id == HistoryMetaData.id
        )
        .join(User, HistoryMetaData.user_id == User.id)
        .filter(ArchiveDocument.document_id.in_(document_ids))
        .subquery('t')
    )
    query = DBSession.query(
        t.c.document_id, t.c.user_id, t.c.name, t.c.written_at
    ).filter(t.c.rank == 1)

    # created_at: when the first version was written (the deletion period of
    # the personal documents starts then, see is_in_deletion_period)
    return {
        document_id: {
            'name': name,
            'user_id': user_id,
            'created_at': written_at.isoformat(),
        }
        for document_id, user_id, name, written_at in query
    }


def has_been_created_by(document_id, user_id):
    """Check if the user created the first version of this document.

    Check if passed user_id is the id of the user that has created
    the initial version of this document, whatever the language.
    """
    creators = get_creators([document_id])
    creator_info = creators.get(document_id)

    return creator_info and creator_info['user_id'] == user_id


# how long the author of a personal document (an outing, a personal image...)
# may delete it, from its first version; then only a moderator
DELETION_PERIOD = timedelta(days=30)


def is_in_deletion_period(document_id):
    """Tell whether the first version of this document is recent enough to delete it."""
    written_at = (
        DBSession.query(HistoryMetaData.written_at.label('written_at'))
        .select_from(HistoryMetaData)
        .join(
            DocumentVersion, DocumentVersion.history_metadata_id == HistoryMetaData.id
        )
        .filter(DocumentVersion.document_id == document_id)
        .order_by(asc(HistoryMetaData.written_at))
        .limit(1)
        .scalar()
    )
    return datetime.now(UTC) - written_at <= DELETION_PERIOD
