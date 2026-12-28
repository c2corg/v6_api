from sqlalchemy.orm import joinedload, load_only
from sqlalchemy.sql.expression import desc

from c2corg_api.models import DBSession
from c2corg_api.models.common.document_types import (
    AREA_TYPE,
    ARTICLE_TYPE,
    BOOK_TYPE,
    MAP_TYPE,
    OUTING_TYPE,
    USERPROFILE_TYPE,
    XREPORT_TYPE,
)
from c2corg_api.models.document import ArchiveDocumentLocale, Document
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.models.user import User
from c2corg_api.views.feed import get_params

# the types left out when no type is asked for
DEFAULT_EXCLUDED_TYPES = [OUTING_TYPE, USERPROFILE_TYPE]

# The types with few documents (a few thousand each). Their changes are rare
# and mostly old: walking the history back from the latest change until a
# page of them is found would read most of documents_versions. They are found
# from their documents instead (see get_changes_of_feed).
FEW_DOCUMENTS_TYPES = frozenset(
    (AREA_TYPE, ARTICLE_TYPE, BOOK_TYPE, MAP_TYPE, XREPORT_TYPE)
)


def read_document_changes(request):
    """Get the public document changes feed.

    Request:
        `GET` `/documents/changes[?limit=...][&token=...][&u=...][&t=...]
        [&l=...][&qa=...]`

    Parameters:
        `limit=...` (optional)
        How many entries should be returned (default: 30).
        The maximum is 50.

        `token=...` (optional)
        The pagination token. When requesting a feed, the response includes
        a `pagination_token`. This token is to be used to request the next
        page.

        `u=...` (optional)
        Changes made by one user.

        `t=...` (optional)
        Changes of documents of these types only (e.g. `r,w`). All types but
        the outings and the profiles by default.

        `l=...` (optional)
        Changes of the locales in these languages only (e.g. `de,it`).

        `qa=...` (optional)
        Changes of documents of these qualities now: from a quality to
        another (e.g. `medium,great`), as the document lists.

        For more information about "continuation token pagination", see:
        http://www.servicedenuages.fr/pagination-continuation-token (fr)
    """
    validated = request.validated
    _, token_id, _, limit = get_params(request, 30)

    changes = get_changes_of_feed(
        token_id,
        limit,
        user_id=validated.get('u'),
        doc_types=validated.get('t'),
        langs=validated.get('l'),
        qualities=validated.get('qa'),
    )
    return load_feed([change.id for change in changes])


def get_changes_of_feed(
    token_id, limit, user_id=None, doc_types=None, langs=None, qualities=None
):
    """Return the id and history entry of the latest versions, newest first."""
    query = DBSession.query(
        DocumentVersion.id, DocumentVersion.history_metadata_id
    ).join(Document)

    if doc_types:
        query = query.filter(Document.type.in_(doc_types))
    else:
        query = query.filter(Document.type.notin_(DEFAULT_EXCLUDED_TYPES))

    # pagination filter
    if token_id is not None:
        query = query.filter(DocumentVersion.history_metadata_id < token_id)

    if user_id is not None:
        query = query.join(HistoryMetaData).filter(HistoryMetaData.user_id == user_id)

    if langs:
        # the version of a locale: an update of the fields every language
        # shares (figures, geometry...) adds a version to each locale
        query = query.filter(DocumentVersion.lang.in_(langs))

    if qualities is not None:
        # the quality of the document now, as shown in the feed (the range of
        # the parameter, as a list)
        query = query.filter(Document.quality.in_(qualities))

    if doc_types and FEW_DOCUMENTS_TYPES.issuperset(doc_types):
        # All the versions of these documents, then the latest ones: from the
        # index of documents.type and the one of documents_versions.document_id
        # (a few thousand rows). Without the fence of MATERIALIZED, PostgreSQL
        # pushes the LIMIT down and walks documents_versions back by
        # history_metadata_id, reading millions of rows for a page of maps.
        versions = query.cte('versions').prefix_with('MATERIALIZED')
        query = DBSession.query(versions.c.id, versions.c.history_metadata_id)
        order = versions.c.history_metadata_id
    else:
        order = DocumentVersion.history_metadata_id

    return query.order_by(desc(order)).limit(limit).all()


def load_feed(version_ids):
    """Return a page of the feed: these versions, newest first."""
    if not version_ids:
        doc_changes = []
    else:
        doc_changes = (
            DBSession.query(DocumentVersion)
            .options(
                load_only(DocumentVersion.lang),
                joinedload(DocumentVersion.history_metadata)
                .load_only(
                    HistoryMetaData.id,
                    HistoryMetaData.user_id,
                    HistoryMetaData.comment,
                    HistoryMetaData.written_at,
                )
                .joinedload(HistoryMetaData.user)
                .load_only(
                    User.id, User.name, User.username, User.lang, User.moderator
                ),
            )
            .options(
                joinedload(DocumentVersion.document).load_only(
                    Document.version,
                    Document.document_id,
                    Document.type,
                    Document.quality,
                )
            )
            .options(
                joinedload(DocumentVersion.document_locales_archive).load_only(
                    ArchiveDocumentLocale.title
                )
            )
            .filter(DocumentVersion.id.in_(version_ids))
            # as get_changes_of_feed: the last one gives the next page
            .order_by(
                desc(DocumentVersion.history_metadata_id), desc(DocumentVersion.id)
            )
            .all()
        )

    if not doc_changes:
        return {'feed': []}

    last_change = doc_changes[-1]
    pagination_token = f'{last_change.history_metadata_id}'

    return {
        'pagination_token': pagination_token,
        'feed': [serialize_change(ch) for ch in doc_changes],
    }


def serialize_change(change):
    return {
        'written_at': change.history_metadata.written_at.isoformat(),
        'lang': change.lang,
        'document': {
            'version': change.document.version,
            'document_id': change.document.document_id,
            'title': change.document_locales_archive.title,
            'type': change.document.type,
            'quality': change.document.quality,
        },
        'user': {
            'user_id': change.history_metadata.user_id,
            'name': change.history_metadata.user.name,
            'username': change.history_metadata.user.username,
            'lang': change.history_metadata.user.lang,
            'moderator': change.history_metadata.user.moderator,
        },
        'version_id': change.id,
        'comment': change.history_metadata.comment,
    }
