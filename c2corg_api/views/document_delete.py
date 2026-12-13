from sqlalchemy.sql.expression import and_, exists, or_, over, select
from sqlalchemy.sql.functions import func

from c2corg_api.models import DBSession, article, image
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.article import ARTICLE_TYPE, ArchiveArticle, Article
from c2corg_api.models.association import Association, AssociationLog
from c2corg_api.models.book import BOOK_TYPE, ArchiveBook, Book
from c2corg_api.models.cache_version import CacheVersion, update_cache_version_full
from c2corg_api.models.common.attributes import image_types
from c2corg_api.models.document import (
    ArchiveDocument,
    ArchiveDocumentGeometry,
    ArchiveDocumentLocale,
    Document,
    DocumentGeometry,
    DocumentLocale,
    get_available_langs,
)
from c2corg_api.models.document_history import (
    DocumentVersion,
    HistoryMetaData,
    get_creators,
    has_been_created_by,
    is_in_deletion_period,
)
from c2corg_api.models.document_topic import DocumentTopic
from c2corg_api.models.es_sync import ESDeletedDocument, ESDeletedLocale
from c2corg_api.models.favourite import Favourite, FavouriteLog
from c2corg_api.models.feed import DocumentChange, update_langs_of_changes
from c2corg_api.models.image import IMAGE_TYPE, ArchiveImage, Image
from c2corg_api.models.outing import (
    OUTING_TYPE,
    ArchiveOuting,
    ArchiveOutingLocale,
    Outing,
    OutingLocale,
)
from c2corg_api.models.route import (
    ROUTE_TYPE,
    ArchiveRoute,
    ArchiveRouteLocale,
    Route,
    RouteLocale,
)
from c2corg_api.models.topo_map_association import TopoMapAssociation
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.models.waypoint import (
    WAYPOINT_TYPE,
    ArchiveWaypoint,
    ArchiveWaypointLocale,
    Waypoint,
    WaypointLocale,
)
from c2corg_api.models.xreport import (
    XREPORT_TYPE,
    ArchiveXreport,
    ArchiveXreportLocale,
    Xreport,
    XreportLocale,
)
from c2corg_api.search.notify_sync import notify_es_syncer
from c2corg_api.views.document_links import linking_documents
from c2corg_api.views.document_trash import keep_deleted_document, keep_deleted_locale
from c2corg_api.views.image import delete_all_files_for_image
from c2corg_api.views.image_embeds import (
    embedding_documents,
    images_embedded_elsewhere,
)
from c2corg_api.views.resource import write
from c2corg_api.views.validation import validate_id, validate_lang
from c2corg_api.web.responses import Empty


def validate_document_type(request, **kwargs):
    if 'id' not in request.validated:
        return

    document_id = request.validated['id']
    document = (
        DBSession.query(Document.type)
        .filter(Document.document_id == document_id)
        .first()
    )

    if not document:
        request.errors.add('querystring', 'document_id', 'document not found')
        request.errors.status = 404
        return

    document_type = document.type
    if document_type not in (
        WAYPOINT_TYPE,
        ROUTE_TYPE,
        OUTING_TYPE,
        IMAGE_TYPE,
        ARTICLE_TYPE,
        BOOK_TYPE,
        XREPORT_TYPE,
    ):
        request.errors.add(
            'querystring', 'document_id', 'Unsupported type when deleting document'
        )
        return
    request.validated['document_type'] = document_type


def validate_document(request, **kwargs):
    if 'id' not in request.validated or 'document_type' not in request.validated:
        return

    document_id = request.validated['id']
    document_type = request.validated['document_type']

    if 'lang' in request.validated:
        # Tests specific to a locale-only deletion
        lang = request.validated['lang']
        available_langs = get_available_langs(document_id)
        if lang not in available_langs:
            request.errors.add('querystring', 'lang', 'locale not found')
            return
        request.validated['is_only_locale'] = len(available_langs) == 1
        if not request.validated['is_only_locale']:
            # When there are other locales left, the whole document is not
            # deleted. Following tests are then not required.
            request.validated['document_type'] = document_type
            return

    if document_type == WAYPOINT_TYPE:
        if _is_main_waypoint_of_route(document_id):
            request.errors.add(
                'querystring',
                'document_id',
                'This waypoint cannot be deleted because it is a main waypoint.',
            )
            return

        if _is_only_waypoint_of_route(document_id):
            request.errors.add(
                'querystring',
                'document_id',
                'This waypoint cannot be deleted because '
                'it is the only waypoint associated to some routes.',
            )
            return

    elif document_type == ROUTE_TYPE:
        if _is_only_route_of_outing(document_id):
            request.errors.add(
                'querystring',
                'document_id',
                'This route cannot be deleted because '
                'it is the only route associated to some outings.',
            )
            return


def _has_other_users(outing_id, user_id):
    """Tell whether other users than this one are linked to the outing."""
    return DBSession.query(
        exists().where(
            Association.parent_document_type == USERPROFILE_TYPE,
            Association.child_document_id == outing_id,
            Association.parent_document_id != user_id,
        )
    ).scalar()


def _is_main_waypoint_of_route(document_id):
    return DBSession.query(
        exists().where(Route.main_waypoint_id == document_id)
    ).scalar()


def _is_only_waypoint_of_route(document_id):
    routes = (
        DBSession.query(Association.child_document_id)
        .filter(
            and_(
                Association.parent_document_id == document_id,
                Association.child_document_type == ROUTE_TYPE,
            )
        )
        .subquery()
    )
    only_waypoint = (
        DBSession.query(Association)
        .filter(
            and_(
                Association.child_document_id == routes.c.child_document_id,
                Association.parent_document_type == WAYPOINT_TYPE,
            )
        )
        .group_by(Association.child_document_id)
        .having(func.count('*') == 1)
        .exists()
    )
    return DBSession.query(only_waypoint).scalar()


def _is_only_route_of_outing(document_id):
    outings = (
        DBSession.query(Association.child_document_id)
        .filter(
            and_(
                Association.parent_document_id == document_id,
                Association.child_document_type == OUTING_TYPE,
            )
        )
        .subquery()
    )
    only_route = (
        DBSession.query(Association)
        .filter(
            and_(
                Association.child_document_id == outings.c.child_document_id,
                Association.parent_document_type == ROUTE_TYPE,
            )
        )
        .group_by(Association.child_document_id)
        .having(func.count('*') == 1)
        .exists()
    )
    return DBSession.query(only_route).scalar()


def validate_requestor(request, **kwargs):
    if request.has_permission('moderator'):
        return

    if 'id' not in request.validated or 'document_type' not in request.validated:
        return

    document_id = request.validated['id']
    document_type = request.validated['document_type']

    # Only personal documents might be deleted
    if document_type in (WAYPOINT_TYPE, ROUTE_TYPE, BOOK_TYPE):
        request.errors.add(
            'querystring', 'document_type', 'No permission to delete this document'
        )
        return

    if not is_in_deletion_period(document_id):
        request.errors.add(
            'querystring',
            'document_id',
            'Only documents less than 30 days old can be deleted',
        )
        return

    user_id = request.authenticated_userid

    if document_type == OUTING_TYPE or document_type == XREPORT_TYPE:
        if not has_been_created_by(document_id, user_id):
            request.errors.add(
                'querystring',
                'document_id',
                'Only the initial author can delete this document',
            )
        elif document_type == OUTING_TYPE and _has_other_users(document_id, user_id):
            # the outing is theirs too: its author unlinks them first
            request.errors.add(
                'querystring',
                'document_id',
                'This outing has other participants: unlink them first',
            )
        return

    if (
        (document_type == IMAGE_TYPE and image.is_personal(document_id))
        or (document_type == ARTICLE_TYPE and article.is_personal(document_id))
    ) and has_been_created_by(document_id, user_id):
        # Deletion is legal
        return

    request.errors.add(
        'querystring', 'document_id', 'No permission to delete this document'
    )


def _delete(request, document_id, document_type, keep=True):
    # kept a while, to be restored by a moderator (see views.document_trash),
    # unless the deletion must leave nothing (e.g. the erasure of an account)
    image_ids = []
    if keep:
        # The erasure of an account deletes each document of the user itself
        # (scripts/users/process_removals.py): no image deleted with them.
        image_ids = personal_images_deleted_with(request, document_id, document_type)
        keep_deleted_document(request, document_id, document_type, image_ids)

    for image_id in image_ids:
        delete_all_files_for_image(image_id, request)
        _delete_document(request, image_id, IMAGE_TYPE)
        update_deleted_documents_list(image_id, IMAGE_TYPE)

    if document_type == IMAGE_TYPE:
        # Files are actually removed only if the transaction succeeds
        delete_all_files_for_image(document_id, request)

    _delete_document(request, document_id, document_type)

    update_deleted_documents_list(document_id, document_type)
    notify_es_syncer(request.registry.queue_config)

    return {}


def _images_linked_only_to(document_id):
    """Return the images linked to this document and to no other: {id: type}."""
    linked = (
        select(Association.child_document_id)
        .where(
            Association.parent_document_id == document_id,
            Association.child_document_type == IMAGE_TYPE,
        )
        .union(
            select(Association.parent_document_id).where(
                Association.child_document_id == document_id,
                Association.parent_document_type == IMAGE_TYPE,
            )
        )
    )
    other_link = exists().where(
        or_(
            and_(
                Association.parent_document_id == Image.document_id,
                Association.child_document_id != document_id,
            ),
            and_(
                Association.child_document_id == Image.document_id,
                Association.parent_document_id != document_id,
            ),
        )
    )
    rows = DBSession.execute(
        select(Image.document_id, Image.image_type).where(
            Image.document_id.in_(linked), ~other_link
        )
    )
    return dict(rows.all())


def personal_images_deleted_with(request, document_id, document_type, images=None):
    """Return the ids of the personal images deleted with a document."""
    # The personal images linked to this document only, uploaded by its
    # author (e.g. the photos of an outing), are deleted with it, kept in the
    # same entry of the deleted documents, and restored with it. The other
    # images linked to it stay, without the link: the collaborative ones and
    # those of other users are listed for the moderators (GET /images/orphans),
    # as are the personal images shown in the text of another document.
    # `images`: the result of _images_linked_only_to, when already read.
    if document_type == IMAGE_TYPE:
        return []
    if images is None:
        images = _images_linked_only_to(document_id)
    image_ids = [i for i, image_type in images.items() if image_type == 'personal']
    if not image_ids:
        return []
    creators = get_creators([document_id, *image_ids])
    author_id = creators.get(document_id, {}).get('user_id')
    image_ids = [
        image_id
        for image_id in image_ids
        if author_id is not None
        and creators.get(image_id, {}).get('user_id') == author_id
    ]
    if not request.has_permission('moderator'):
        # only the images the user could delete (see validate_requestor)
        image_ids = [i for i in image_ids if is_in_deletion_period(i)]
    # an image shown in the text of another document ([img=ID]), or linked
    # from it ([[images/ID|label]]), stays
    kept = images_embedded_elsewhere(image_ids, document_id) | set(
        linking_documents(image_ids, IMAGE_TYPE, excluded_document_id=document_id)
    )
    return sorted(i for i in image_ids if i not in kept)


def read_images_of_deletion(request):
    """Tell what the deletion of a document does to the images linked to it.

    Request:
        `GET` `/documents/delete/{id}/images`

    Response: how many images are deleted with it, and how many stay linked
    to no document, by type; and the texts of other documents that show it
    (an image, [img=ID]) or link to it ([[type/ID|label]], a URL): they break
    (shown before deleting):

        {'deleted': 3,
         'orphaned': {'collaborative': 2, 'personal': 1, 'copyright': 0},
         'embedded_in': [{'document_id': 12, 'document_type': 'r',
                          'title': '...', 'langs': ['fr']}],
         'linked_from': [...]}
    """
    document_id = request.validated['id']
    document_type = request.validated['document_type']
    images = _images_linked_only_to(document_id)
    deleted = set(
        personal_images_deleted_with(request, document_id, document_type, images)
    )
    orphaned = dict.fromkeys(image_types, 0)
    for image_id, image_type in images.items():
        if image_id not in deleted and image_type in orphaned:
            orphaned[image_type] += 1
    embedded_in = (
        embedding_documents([document_id]).get(document_id, [])
        if document_type == IMAGE_TYPE
        else []
    )
    linked_from = linking_documents([document_id], document_type).get(document_id, [])
    return {
        'deleted': len(deleted),
        'orphaned': orphaned,
        'embedded_in': embedded_in,
        'linked_from': linked_from,
    }


def _delete_document(request, document_id, document_type, redirecting=False):
    # Check if documents are redirecting (merged) to the document to delete
    # If yes, delete them first.
    _remove_merged_documents(request, document_id, document_type)
    # the old versions of the documents unmerged since still redirect to it
    _remove_redirects_of_archives(document_id)

    remove_from_cache(document_id)

    # Remove associations and update cache of formerly associated docs
    update_cache_version_full(document_id, document_type)
    _remove_associations(document_id)
    _remove_favourites(document_id)

    clazz, clazz_locale, archive_clazz, archive_clazz_locale = _get_models(
        document_type
    )

    if not redirecting:
        _remove_from_feed(document_id)

    if document_type == IMAGE_TYPE:
        # Remove the references of this image from the feed: also for an image
        # merged into the deleted one (a copy shown in the feed of its upload)
        _remove_image_from_feed(document_id)

    if document_type == WAYPOINT_TYPE:
        _remove_waypoint_from_routes_archives_main_waypoint_id(document_id)
    remove_whole_document(
        document_id, clazz, clazz_locale, archive_clazz, archive_clazz_locale
    )


def _remove_redirects_of_archives(document_id):
    DBSession.query(ArchiveDocument).filter(
        ArchiveDocument.redirects_to == document_id
    ).update({ArchiveDocument.redirects_to: None}, synchronize_session=False)


def _remove_merged_documents(request, document_id, document_type):
    # the documents redirecting to this one now: not those whose merge was
    # undone since (views.document_unmerge), whose old versions still redirect
    # (the same as views.document_trash._capture_document)
    merged_document_ids = [
        row[0]
        for row in DBSession.query(Document.document_id)
        .filter(Document.redirects_to == document_id)
        .all()
    ]
    for merged_document_id in merged_document_ids:
        _delete_document(request, merged_document_id, document_type, True)


@write(
    validators=[
        validate_id,
        validate_document_type,
        validate_requestor,
        validate_document,
    ],
    permission='authenticated',
    json=True,
)
def delete_document(request):
    """
    Delete a document.

    Request:
        `DELETE` `/documents/delete/{id}`
    """
    document_id = request.validated['id']
    document_type = request.validated['document_type']

    # Note: if an error occurs while deleting, SqlAlchemy will
    # automatically cancel all DB changes.

    return _delete(request, document_id, document_type)


@write(
    validators=[
        validate_id,
        validate_lang,
        validate_document_type,
        validate_document,
    ],
    permission='moderator',
    json=True,
)
def delete_document_locale(request):
    """
    Delete a document locale.

    Request:
        `DELETE` `/documents/delete/{id}/{lang}`
    """
    document_id = request.validated['id']
    document_type = request.validated['document_type']
    lang = request.validated['lang']

    # Note: if an error occurs while deleting, SqlAlchemy will
    # automatically cancel all DB changes.

    # If only one locale is available, deleting it implies to remove
    # the whole document.
    if request.validated['is_only_locale']:
        return _delete(request, document_id, document_type)

    keep_deleted_locale(request, document_id, document_type, lang)

    clazz, clazz_locale, archive_clazz, archive_clazz_locale = _get_models(
        document_type
    )

    _remove_locale_versions(document_id, lang)
    _remove_archive_locale(archive_clazz_locale, document_id, lang)
    _remove_locale(clazz_locale, document_id, lang)
    update_langs_of_changes(document_id)

    update_cache_version_full(document_id, document_type)

    update_deleted_locales_list(document_id, document_type, lang)
    notify_es_syncer(request.registry.queue_config)

    return {}


def remove_whole_document(
    document_id, clazz, clazz_locale, archive_clazz, archive_clazz_locale
):
    # Order of removals depends on foreign key constraints
    _remove_versions(document_id)
    _remove_archive_locale(archive_clazz_locale, document_id)
    _remove_archive_geometry(document_id)
    _remove_archive(archive_clazz, document_id)
    _remove_locale(clazz_locale, document_id)
    _remove_geometry(document_id)
    _remove_figures(clazz, document_id)
    _remove_associations(document_id)
    # When all references have been deleted, finally remove the main
    # document entry:
    _remove_document(document_id)


def _get_models(document_type):
    if document_type == WAYPOINT_TYPE:
        return Waypoint, WaypointLocale, ArchiveWaypoint, ArchiveWaypointLocale
    if document_type == ROUTE_TYPE:
        return Route, RouteLocale, ArchiveRoute, ArchiveRouteLocale
    if document_type == OUTING_TYPE:
        return Outing, OutingLocale, ArchiveOuting, ArchiveOutingLocale
    if document_type == IMAGE_TYPE:
        return Image, None, ArchiveImage, None
    if document_type == ARTICLE_TYPE:
        return Article, None, ArchiveArticle, None
    if document_type == BOOK_TYPE:
        return Book, None, ArchiveBook, None
    if document_type == XREPORT_TYPE:
        return Xreport, XreportLocale, ArchiveXreport, ArchiveXreportLocale
    raise AssertionError(f'unexpected document type {document_type}')


def remove_from_cache(document_id):
    DBSession.query(CacheVersion).filter(
        CacheVersion.document_id == document_id
    ).delete()


def _remove_versions(document_id):
    history_metadata_ids = [
        row[0]
        for row in DBSession.query(DocumentVersion.history_metadata_id)
        .filter(DocumentVersion.document_id == document_id)
        .all()
    ]
    DBSession.query(DocumentVersion).filter(
        DocumentVersion.document_id == document_id
    ).delete()
    _remove_unused_history_metadata(history_metadata_ids)


def _remove_unused_history_metadata(history_metadata_ids):
    """Remove the history metadata entries no version refers to any more."""
    # an entry may be shared with the versions of other documents (documents
    # changed in one changeset, as the migration from v5 did): those stay
    if history_metadata_ids:
        DBSession.execute(
            HistoryMetaData.__table__.delete()
            .where(HistoryMetaData.id.in_(history_metadata_ids))
            .where(
                ~exists().where(
                    DocumentVersion.history_metadata_id == HistoryMetaData.id
                )
            )
        )


def _remove_locale_versions(document_id, lang):
    # Only history metadata not shared with other locales should be removed.
    # This subquery gets the list of history_metadata_id with their lang and
    # number of associated locales:
    t = (
        DBSession.query(
            DocumentVersion.history_metadata_id,
            DocumentVersion.lang,
            over(
                func.count('*'), partition_by=DocumentVersion.history_metadata_id
            ).label('cnt'),
        )
        .filter(DocumentVersion.document_id == document_id)
        .subquery('t')
    )
    # Gets the list of history_metadata_id associated only
    # to the current locale:
    history_metadata_ids = [
        row[0]
        for row in DBSession.query(t.c.history_metadata_id)
        .filter(t.c.lang == lang)
        .filter(t.c.cnt == 1)
        .all()
    ]

    DBSession.query(DocumentVersion).filter(
        DocumentVersion.document_id == document_id
    ).filter(DocumentVersion.lang == lang).delete()

    _remove_unused_history_metadata(history_metadata_ids)


def _remove_archive_locale(archive_clazz_locale, document_id, lang=None):
    if archive_clazz_locale:
        query = DBSession.query(ArchiveDocumentLocale.id).filter(
            ArchiveDocumentLocale.document_id == document_id
        )
        if lang:
            query = query.filter(ArchiveDocumentLocale.lang == lang)
        archive_document_locale_ids = query.scalar_subquery()
        DBSession.execute(
            archive_clazz_locale.__table__.delete().where(
                archive_clazz_locale.id.in_(archive_document_locale_ids)
            )
        )

    query = DBSession.query(ArchiveDocumentLocale).filter(
        ArchiveDocumentLocale.document_id == document_id
    )
    if lang:
        query = query.filter(ArchiveDocumentLocale.lang == lang)
    query.delete()


def _remove_locale(clazz_locale, document_id, lang=None):
    query = DBSession.query(DocumentLocale.id).filter(
        DocumentLocale.document_id == document_id
    )
    if lang:
        query = query.filter(DocumentLocale.lang == lang)
    document_locale_ids = query.scalar_subquery()
    # Remove links to comments (comments themselves are not removed)
    DBSession.execute(
        DocumentTopic.__table__.delete().where(
            DocumentTopic.document_locale_id.in_(document_locale_ids)
        )
    )

    if clazz_locale:
        DBSession.execute(
            clazz_locale.__table__.delete().where(
                clazz_locale.id.in_(document_locale_ids)
            )
        )

    query = DBSession.query(DocumentLocale).filter(
        DocumentLocale.document_id == document_id
    )
    if lang:
        query = query.filter(DocumentLocale.lang == lang)
    query.delete()


def _remove_archive_geometry(document_id):
    DBSession.query(ArchiveDocumentGeometry).filter(
        ArchiveDocumentGeometry.document_id == document_id
    ).delete()


def _remove_geometry(document_id):
    DBSession.query(DocumentGeometry).filter(
        DocumentGeometry.document_id == document_id
    ).delete()


def _remove_archive(archive_clazz, document_id):
    archive_document_ids = (
        DBSession.query(ArchiveDocument.id)
        .filter(ArchiveDocument.document_id == document_id)
        .scalar_subquery()
    )
    DBSession.execute(
        archive_clazz.__table__.delete().where(
            archive_clazz.id.in_(archive_document_ids)
        )
    )

    DBSession.query(ArchiveDocument).filter(
        ArchiveDocument.document_id == document_id
    ).delete()


def _remove_figures(clazz, document_id):
    DBSession.query(clazz).filter(clazz.document_id == document_id).delete()


def _remove_document(document_id):
    DBSession.query(Document).filter(Document.document_id == document_id).delete()


def _remove_from_feed(document_id):
    DBSession.query(DocumentChange).filter(
        DocumentChange.document_id == document_id
    ).delete()


def _remove_image_from_feed(document_id):
    # If removed doc is an image, it might be needed to remove
    # any reference to this image in feed items
    items = (
        DBSession.query(DocumentChange)
        .filter(
            or_(
                DocumentChange.image1_id == document_id,
                DocumentChange.image2_id == document_id,
                DocumentChange.image3_id == document_id,
            )
        )
        .all()
    )
    for item in items:
        if (
            item.change_type == 'added_photos'
            and item.image1_id == document_id
            and not item.image2_id
        ):
            # Remove feed item if no other image was added
            DBSession.delete(item)
        else:
            # Shift image references in the feed item
            if item.image1_id == document_id:
                item.image1_id = item.image2_id
                item.image2_id = item.image3_id
            elif item.image2_id == document_id:
                item.image2_id = item.image3_id
            item.image3_id = None
            item.more_images = False


def _remove_waypoint_from_routes_archives_main_waypoint_id(document_id):
    DBSession.query(ArchiveRoute).filter(
        ArchiveRoute.main_waypoint_id == document_id
    ).update({ArchiveRoute.main_waypoint_id: None})


def _remove_associations(document_id):
    DBSession.query(Association).filter(
        or_(
            Association.parent_document_id == document_id,
            Association.child_document_id == document_id,
        )
    ).delete()
    DBSession.query(AssociationLog).filter(
        or_(
            AssociationLog.parent_document_id == document_id,
            AssociationLog.child_document_id == document_id,
        )
    ).delete()
    DBSession.query(TopoMapAssociation).filter(
        TopoMapAssociation.document_id == document_id
    ).delete()
    DBSession.query(AreaAssociation).filter(
        AreaAssociation.document_id == document_id
    ).delete()


def _remove_favourites(document_id):
    DBSession.query(Favourite).filter(Favourite.document_id == document_id).delete()
    DBSession.query(FavouriteLog).filter(
        FavouriteLog.document_id == document_id
    ).delete()


def update_deleted_documents_list(document_id, document_type):
    DBSession.add(ESDeletedDocument(document_id=document_id, type=document_type))


def update_deleted_locales_list(document_id, document_type, lang):
    DBSession.add(
        ESDeletedLocale(document_id=document_id, type=document_type, lang=lang)
    )


# their answers, for the OpenAPI document (web.openapi.document_responses)
delete_document.response_schema = Empty
delete_document_locale.response_schema = Empty
