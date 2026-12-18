from sqlalchemy import text
from sqlalchemy.sql.schema import CheckConstraint, Column, ForeignKey, Identity, Index
from sqlalchemy.sql.sqltypes import BigInteger, DateTime, Integer, String, Text

from c2corg_api.models import Base, schema, users_schema


class ExternalLink(Base):
    """A link to another site of a document: in the text of a locale, or a field."""

    # A link of a text: one row per locale and URL, kept up to date when a
    # locale is saved, with the document links (see
    # views.markdown.update_text_references), removed with the locale
    # (cascade). A link of an address field (the site of a hut, of a book: see
    # FIELD_LINKS): one row per document and field, no locale, kept up to
    # date when the document is saved (update_field_links). Removed with the
    # document. The links of merged documents stay: queries leave them out, as
    # for the document links. The full URLs of the documents of the site are
    # document links, not external links; the other URLs of the site (forum,
    # media...) are external links.

    __tablename__ = 'external_links'

    id = Column(BigInteger, Identity(), primary_key=True)

    # None: a link of a field
    document_locale_id = Column(
        Integer,
        ForeignKey(schema + '.documents_locales.id', ondelete='CASCADE'),
    )

    # the field of the document holding the address (`url`); None: a text
    field = Column(String(20))

    # as the reader gets it (the href of the cooked HTML, unescaped)
    url = Column(Text, nullable=False)

    # lowercase, without the port nor a final dot: the links of a site
    host = Column(String(255), nullable=False)

    # the document, and the lang of the locale (None: a field), which never
    # change
    document_id = Column(
        Integer,
        ForeignKey(schema + '.documents.document_id', ondelete='CASCADE'),
        nullable=False,
    )

    lang = Column(String(2))

    # the text of the link (300 characters at most), '' for an image alone;
    # None: the URL written alone (a bare address made a link, <https://...>)
    # or a field. The first label of the locale's texts, if any.
    label = Column(String(300))

    # when and by whom the link was added to this text (the author of the
    # version that added it), kept while the text keeps it; None for the links
    # added before it was recorded, or found again by rebuild_text_references
    added_at = Column(DateTime(timezone=True))
    added_by = Column(
        Integer,
        ForeignKey(users_schema + '.user.id', ondelete='SET NULL'),
    )

    __table_args__ = (
        CheckConstraint(
            '(document_locale_id IS NULL) = (field IS NOT NULL)',
            name='external_links_text_or_field',
        ),
        Index(
            'uq_external_links_locale_url',
            'document_locale_id',
            'url',
            unique=True,
            postgresql_where=text('document_locale_id IS NOT NULL'),
        ),
        Index(
            'uq_external_links_document_field',
            'document_id',
            'field',
            unique=True,
            postgresql_where=text('field IS NOT NULL'),
        ),
        Index('ix_guidebook_external_links_url', 'url'),
        Index('ix_guidebook_external_links_added_at', 'added_at'),
        Index('ix_guidebook_external_links_host', 'host'),
        Index('ix_guidebook_external_links_document_id', 'document_id'),
        {'schema': schema},
    )
