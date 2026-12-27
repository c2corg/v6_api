"""The actions on documents: merge, protect, revert, mask versions, delete."""
# The routes call the functions of views/ through web.handlers, with the
# checks their decorators declare (see web.documents.include_document_writes).

from typing import Annotated, Literal

from fastapi import Depends, Query, Request

from c2corg_api.models.common.attributes import activities
from c2corg_api.views.document_delete import (
    delete_document,
    delete_document_locale,
    read_images_of_deletion,
    validate_document,
    validate_document_type,
    validate_requestor,
)
from c2corg_api.views.document_links import read_broken_links
from c2corg_api.views.document_merge import merge_documents
from c2corg_api.views.document_protect import protect_document, unprotect_document
from c2corg_api.views.document_revert import revert_document
from c2corg_api.views.document_trash import (
    read_deleted_document,
    read_deleted_documents,
    restore_deleted_document,
)
from c2corg_api.views.document_unmerge import unmerge_document
from c2corg_api.views.document_version_mask import mask_version, unmask_version
from c2corg_api.views.external_links import (
    archive_external_link,
    read_document_external_links,
    read_external_links,
    recheck_external_link,
    replace_external_link,
    review_external_host,
    review_external_link,
)
from c2corg_api.views.image_duplicates import (
    dismiss_duplicate_images,
    read_duplicate_images,
)
from c2corg_api.views.image_embeds import read_broken_embeds
from c2corg_api.views.image_orphans import read_orphan_images
from c2corg_api.views.image_rotate import rotate_image
from c2corg_api.views.link_suggestions import (
    apply_link_suggestions,
    dismiss_link_suggestion,
    match_link_suggestions_view,
    read_document_link_suggestions,
    read_link_suggestion_stats,
    read_link_suggestions,
    set_link_suggestion_name,
    undo_link_suggestion,
)
from c2corg_api.views.missing_access import (
    dismiss_missing_access,
    read_access_suggestions,
    read_missing_accesses,
    restore_missing_access,
    validate_place,
)
from c2corg_api.views.site_addresses import (
    read_document_link,
    read_site_addresses,
    rewrite_site_addresses,
)
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.checks import permission_check
from c2corg_api.web.documents import handler_arguments, include_handler_write
from c2corg_api.web.handlers import serve_read, typed_values
from c2corg_api.web.params import (
    DocType,
    Id,
    ImageType,
    Lang,
    Limit,
    Offset,
    day,
    id_list,
    natural,
    within,
)
from c2corg_api.web.responses import moderation
from c2corg_api.web.responses.external_links import (
    DocumentExternalLinks,
    ExternalLinks,
)
from c2corg_api.web.responses.link_suggestions import (
    DocumentLinkSuggestions,
    LinkSuggestions,
    LinkSuggestionStats,
)
from c2corg_api.web.responses.missing_access import AccessSuggestions, MissingAccesses

Activity = Literal[tuple(activities)]
User = Annotated[CurrentUser | None, Depends(current_user)]
Moderator = Annotated[None, Depends(permission_check('moderator'))]

# the waypoints linked to a document being edited: enough for any, in a URL
WAYPOINTS_MAX = 100

# (path, HTTP method, function, tag, summary); a numeric id only, as the
# document routes
WRITES = [
    (
        '/documents/merge',
        'POST',
        merge_documents,
        tags.MODERATION,
        'Merge a document into another',
    ),
    (
        '/documents/protect',
        'POST',
        protect_document,
        tags.MODERATION,
        'Protect a document from editing',
    ),
    (
        '/documents/unprotect',
        'POST',
        unprotect_document,
        tags.MODERATION,
        'Open a protected document to editing',
    ),
    (
        '/documents/revert',
        'POST',
        revert_document,
        tags.MODERATION,
        'Revert a document locale to an old version',
    ),
    (
        '/versions/mask',
        'POST',
        mask_version,
        tags.MODERATION,
        'Mask a version of a document',
    ),
    (
        '/versions/unmask',
        'POST',
        unmask_version,
        tags.MODERATION,
        'Unmask a version of a document',
    ),
    (
        '/documents/delete/{id:int}',
        'DELETE',
        delete_document,
        tags.DOCUMENTS,
        'Delete a document',
    ),
    (
        '/documents/delete/{id:int}/{lang}',
        'DELETE',
        delete_document_locale,
        tags.MODERATION,
        'Delete a locale of a document',
    ),
    (
        '/documents/deleted/{id:int}/restore',
        'POST',
        restore_deleted_document,
        tags.MODERATION,
        'Restore a deleted document or locale',
    ),
    (
        '/documents/merged/{id:int}/unmerge',
        'POST',
        unmerge_document,
        tags.MODERATION,
        'Undo a merge',
    ),
    (
        '/images/duplicates/dismiss',
        'POST',
        dismiss_duplicate_images,
        tags.LINK_AND_IMAGE_CHECKS,
        'Dismiss images listed as duplicates',
    ),
    (
        '/images/rotate',
        'POST',
        rotate_image,
        tags.IMAGES,
        'Rotate an image',
    ),
    (
        '/documents/external-links/review',
        'POST',
        review_external_link,
        tags.LINK_AND_IMAGE_CHECKS,
        'Review a link to another site',
    ),
    (
        '/documents/external-links/review-host',
        'POST',
        review_external_host,
        tags.LINK_AND_IMAGE_CHECKS,
        'Trust the links to a host',
    ),
    (
        '/documents/external-links/recheck',
        'POST',
        recheck_external_link,
        tags.LINK_AND_IMAGE_CHECKS,
        'Check a link again at the next run',
    ),
    (
        '/documents/external-links/replace',
        'POST',
        replace_external_link,
        tags.LINK_AND_IMAGE_CHECKS,
        'Replace a moved link by its new address',
    ),
    (
        '/documents/external-links/archive',
        'POST',
        archive_external_link,
        tags.LINK_AND_IMAGE_CHECKS,
        'Decide on the archived copy of a link',
    ),
    (
        '/documents/link-suggestions/apply',
        'POST',
        apply_link_suggestions,
        tags.LINK_AND_IMAGE_CHECKS,
        'Apply suggested internal links to a text',
    ),
    (
        '/documents/link-suggestions/dismiss',
        'POST',
        dismiss_link_suggestion,
        tags.LINK_AND_IMAGE_CHECKS,
        'Dismiss a suggested internal link',
    ),
    (
        '/documents/link-suggestions/match',
        'POST',
        match_link_suggestions_view,
        tags.DOCUMENTS,
        'List the names to link in a text being edited',
    ),
    (
        '/documents/link-suggestions/undo',
        'POST',
        undo_link_suggestion,
        tags.LINK_AND_IMAGE_CHECKS,
        'Undo a decision on a suggested internal link',
    ),
    (
        '/documents/link-suggestions/name',
        'POST',
        set_link_suggestion_name,
        tags.LINK_AND_IMAGE_CHECKS,
        'Set how a name is suggested as an internal link',
    ),
    (
        '/documents/missing-access/dismiss',
        'POST',
        dismiss_missing_access,
        tags.LINK_AND_IMAGE_CHECKS,
        'Tell that a route, a hut or a climbing site needs no access',
    ),
    (
        '/documents/missing-access/restore',
        'POST',
        restore_missing_access,
        tags.LINK_AND_IMAGE_CHECKS,
        'List again a document told to need no access',
    ),
    (
        '/documents/site-addresses/rewrite',
        'POST',
        rewrite_site_addresses,
        tags.LINK_AND_IMAGE_CHECKS,
        'Rewrite the addresses of the site as links',
    ),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint, tag, summary in (
        (
            '/documents/deleted',
            deleted_documents,
            tags.MODERATION,
            'List the deletions and merges to undo',
        ),
        (
            '/documents/deleted/{id:int}',
            deleted_document,
            tags.MODERATION,
            'Get a deleted document',
        ),
        (
            '/images/orphans',
            orphan_images,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the images linked to no document',
        ),
        (
            '/images/broken-embeds',
            broken_embeds,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the images shown in texts that do not show',
        ),
        (
            '/documents/broken-links',
            broken_links,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the broken links of the texts',
        ),
        (
            '/documents/site-addresses',
            site_addresses,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the documents linking to the site by address',
        ),
        (
            '/documents/link/{id:int}',
            document_link,
            tags.DOCUMENTS,
            'Get the link and title of a document',
        ),
        (
            '/documents/external-links',
            external_links,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the checked links to other sites, by host',
        ),
        (
            '/documents/external-links/{id:int}',
            document_external_links,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the links of a document that need a look',
        ),
        (
            '/documents/link-suggestions',
            link_suggestions,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the suggested internal links, by text',
        ),
        (
            '/documents/link-suggestions/stats',
            link_suggestion_stats,
            tags.LINK_AND_IMAGE_CHECKS,
            'Count the decisions on the suggested internal links',
        ),
        (
            '/documents/link-suggestions/{id:int}',
            document_link_suggestions,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the suggested internal links of a document',
        ),
        (
            '/documents/missing-access',
            missing_accesses,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the routes, huts or climbing sites without access',
        ),
        (
            '/documents/access-suggestions',
            access_suggestions,
            tags.DOCUMENTS,
            'Suggest accesses for a document being edited',
        ),
        (
            '/images/duplicates',
            duplicate_images,
            tags.LINK_AND_IMAGE_CHECKS,
            'List the sets of duplicate images',
        ),
        (
            '/documents/delete/{id:int}/images',
            images_of_deletion,
            tags.DOCUMENTS,
            'Count the images a deletion takes along',
        ),
    ):
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tag],
        )
    for path, http_method, function, tag, summary in WRITES:
        include_handler_write(
            app,
            path,
            http_method,
            function,
            *handler_arguments(function),
            tag=tag,
            summary=summary,
        )


def deleted_documents(
    request: Request,
    user: User,
    _: Moderator,
    offset: Annotated[
        Offset | None, Query(description='The first deleted document, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
    type: Annotated[
        DocType | None, Query(description='Only the documents of this type.')
    ] = None,
    author: Annotated[
        natural('author') | None,
        Query(description='Only the documents written by this user.'),
    ] = None,
    deleted_by: Annotated[
        natural('deleted_by') | None,
        Query(description='Only the documents deleted by this user.'),
    ] = None,
    deleted_since: Annotated[
        day('deleted_since') | None,
        Query(description='Only the documents deleted this day or after.'),
    ] = None,
    deleted_until: Annotated[
        day('deleted_until') | None,
        Query(description='Only the documents deleted this day or before.'),
    ] = None,
    kind: Annotated[
        Literal['deleted', 'merged'] | None,
        Query(description='Only the deletions, or only the merges.'),
    ] = None,
):
    """Return the deletions and merges a moderator can undo, the last first."""
    validated = {
        'offset': offset,
        'limit': limit,
        'type': type,
        'author': author,
        'deleted_by': deleted_by,
        'deleted_since': deleted_since,
        'deleted_until': deleted_until,
        'kind': kind,
    }
    return serve_read(request, user, [typed_values(validated)], read_deleted_documents)


def deleted_document(request: Request, user: User, _: Moderator, id: Id):
    """Return a deleted document: its locales and the rows kept."""
    validated = {'id': id}
    return serve_read(request, user, [typed_values(validated)], read_deleted_document)


def orphan_images(
    request: Request,
    user: User,
    _: Moderator,
    offset: Annotated[
        Offset | None, Query(description='The first image, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
    image_type: Annotated[
        ImageType | None, Query(description='Only the images of this type.')
    ] = None,
):
    """Return the images linked to no document, the last created first."""
    validated = {'offset': offset, 'limit': limit, 'image_type': image_type}
    return serve_read(request, user, [typed_values(validated)], read_orphan_images)


def broken_embeds(
    request: Request,
    user: User,
    _: Moderator,
    offset: Annotated[
        Offset | None, Query(description='The first embed, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
):
    """Return the images shown in texts ([img=ID]) that do not show."""
    validated = {'offset': offset, 'limit': limit}
    return serve_read(request, user, [typed_values(validated)], read_broken_embeds)


def broken_links(
    request: Request,
    user: User,
    _: Moderator,
    offset: Annotated[
        Offset | None, Query(description='The first link, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
):
    """Return the broken links in the texts of the collaborative documents."""
    validated = {'offset': offset, 'limit': limit}
    return serve_read(request, user, [typed_values(validated)], read_broken_links)


def external_links(
    request: Request,
    user: User,
    _: Moderator,
    status: Annotated[
        str | None,
        Query(
            max_length=200,
            description='Comma separated: gone (said so by a moderator), dead, '
            'failing, parked, suspect, offsite, moved, blocked, ok, unchecked. By '
            'default the ones that need a look (gone, dead, failing, parked, '
            'suspect, offsite).',
        ),
    ] = None,
    host: Annotated[
        str | None, Query(max_length=255, description='The links of one host.')
    ] = None,
    reviewed: Annotated[
        bool | None,
        Query(
            description='The links reviewed genuine, or of a trusted host, '
            'instead of the others.'
        ),
    ] = None,
    q: Annotated[
        str | None,
        Query(max_length=300, description='The links whose address contains it.'),
    ] = None,
    new: Annotated[
        bool | None,
        Query(
            description='The links added to collaborative texts in the last 30 days '
            'by contributors and not reviewed yet, whatever their status, the last '
            'added first.'
        ),
    ] = None,
    hand: Annotated[
        bool | None,
        Query(
            description='The links of the sites the checker cannot read, to '
            'check by hand (never, or more than a year ago), whatever their '
            'status.'
        ),
    ] = None,
    archived: Annotated[
        bool | None,
        Query(
            description='The links replaced by their archived copy (Wayback '
            'Machine), the last decided first, with the documents linking the '
            'copy.'
        ),
    ] = None,
    video: Annotated[
        bool | None,
        Query(
            description='The links of the video sites (YouTube, Vimeo, '
            'Dailymotion), whatever their status, the videos their site says '
            'removed or not playable on other sites first.'
        ),
    ] = None,
    offset: Annotated[
        Offset | None, Query(description='The first link, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
):
    """Return the checked links to other sites of collaborative documents, by host."""
    validated = {
        'status': status,
        'host': host,
        'reviewed': reviewed,
        'q': q,
        'hand': hand,
        'new': new,
        'archived': archived,
        'video': video,
        'offset': offset,
        'limit': limit,
    }
    return serve_read(request, user, [typed_values(validated)], read_external_links)


def document_external_links(request: Request, user: User, _: Moderator, id: Id):
    """Return the links to other sites of a document that need a look, marked."""
    validated = {'id': id}
    return serve_read(
        request, user, [typed_values(validated)], read_document_external_links
    )


def link_suggestions(
    request: Request,
    user: User,
    _: Moderator,
    level: Annotated[
        Literal['high', 'check'] | None,
        Query(description='high: reliable; check: to look at.'),
    ] = None,
    rule: Annotated[
        str | None,
        Query(
            max_length=30,
            description='One rule, e.g. `assoc_full`, `generic_parking`, `duplicate`.',
        ),
    ] = None,
    action: Annotated[
        Literal['add', 'remove', 'retarget'] | None,
        Query(description='A link to add, to remove or to retarget.'),
    ] = None,
    doc_type: Annotated[
        DocType | None, Query(description='The texts of one document type.')
    ] = None,
    lang: Annotated[
        Lang | None, Query(description='The texts in one language.')
    ] = None,
    area: Annotated[
        int | None,
        Query(ge=0, description='The texts of the documents in this area (its id).'),
    ] = None,
    offset: Annotated[
        Offset | None, Query(description='The first text, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
):
    """Return the suggested internal links of the texts, the most first."""
    validated = {
        'level': level,
        'rule': rule,
        'action': action,
        'doc_type': doc_type,
        'lang': lang,
        'area': area,
        'offset': offset,
        'limit': limit,
    }
    return serve_read(request, user, [typed_values(validated)], read_link_suggestions)


def document_link_suggestions(request: Request, user: User, _: Moderator, id: Id):
    """Return the suggested internal links of a document, with its texts."""
    validated = {'id': id}
    return serve_read(
        request, user, [typed_values(validated)], read_document_link_suggestions
    )


def link_suggestion_stats(
    request: Request,
    user: User,
    _: Moderator,
    days: Annotated[
        int | None,
        Query(ge=1, le=3650, description='The decisions of the last days: 90.'),
    ] = None,
):
    """Return the measures of the rules, the names dismissed and the runs."""
    validated = {'days': days}
    return serve_read(
        request, user, [typed_values(validated)], read_link_suggestion_stats
    )


def site_addresses(
    request: Request,
    user: User,
    _: Moderator,
    offset: Annotated[
        Offset | None, Query(description='The first document, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
):
    """Return the collaborative documents writing links to the site as addresses."""
    validated = {'offset': offset, 'limit': limit}
    return serve_read(request, user, [typed_values(validated)], read_site_addresses)


def document_link(
    request: Request,
    user: User,
    id: Id,
    lang: Annotated[
        Lang | None, Query(description='The language of the title.')
    ] = None,
):
    """Return a document as a [[type/id|label]] links it: its link and title."""
    validated = {'id': id, 'lang': lang}
    return serve_read(request, user, [typed_values(validated)], read_document_link)


document_link.described = True


def duplicate_images(
    request: Request,
    user: User,
    _: Moderator,
    offset: Annotated[
        Offset | None, Query(description='The first set, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many sets: 30 by default, 100 at most.')
    ] = None,
    same_document: Annotated[
        bool | None,
        Query(description='Only the sets with two images linked to one document.'),
    ] = None,
):
    """Return the sets of duplicate images, the last uploaded first."""
    validated = {'offset': offset, 'limit': limit, 'same_document': same_document}
    return serve_read(request, user, [typed_values(validated)], read_duplicate_images)


def missing_accesses(
    request: Request,
    user: User,
    _: Moderator,
    kind: Annotated[
        Literal['routes', 'huts', 'climbing_sites'] | None,
        Query(description='The routes (by default), the huts or the climbing sites.'),
    ] = None,
    activity: Annotated[
        Activity | None,
        Query(description='Only the routes with this activity; not for the others.'),
    ] = None,
    area: Annotated[
        natural('area') | None,
        Query(description='Only the documents in this area (its id).'),
    ] = None,
    dismissed: Annotated[
        bool | None,
        Query(description='The ones told to need no access, instead of the others.'),
    ] = None,
    offset: Annotated[
        Offset | None, Query(description='The first document, from 0.')
    ] = None,
    limit: Annotated[
        Limit | None, Query(description='How many: 30 by default, 100 at most.')
    ] = None,
):
    """Return the documents without access, the most used first."""
    validated = {
        'kind': kind,
        'activity': activity,
        'area': area,
        'dismissed': dismissed,
        'offset': offset,
        'limit': limit,
    }
    return serve_read(request, user, [typed_values(validated)], read_missing_accesses)


def access_suggestions(
    request: Request,
    user: User,
    _: Annotated[None, Depends(permission_check('authenticated'))],
    lon: Annotated[
        within('lon', 180) | None,
        Query(
            description='The longitude (WGS 84) of the start of the track of the '
            'document, or of its point without one.'
        ),
    ] = None,
    lat: Annotated[
        # as far as Web Mercator goes
        within('lat', 85) | None,
        Query(description='The latitude (WGS 84), with the longitude.'),
    ] = None,
    waypoints: Annotated[
        id_list('waypoints', WAYPOINTS_MAX) | None,
        Query(
            description='The ids of the waypoints linked to the document, comma '
            f'separated, {WAYPOINTS_MAX} at most: their accesses come first. An '
            'access among them is not suggested again.'
        ),
    ] = None,
    route: Annotated[
        natural('route') | None,
        Query(
            description='The id of the route being edited, once saved: the '
            'accesses the tracks of its outings are near come first.'
        ),
    ] = None,
):
    """Return the accesses a document may start from, saved or not."""
    # given by the editor, not read from the document: it may not be saved yet
    validated = {'lon': lon, 'lat': lat, 'waypoints': waypoints, 'route': route}
    return serve_read(
        request,
        user,
        [typed_values(validated), validate_place],
        read_access_suggestions,
    )


access_suggestions.permission = 'authenticated'
access_suggestions.described = True


def images_of_deletion(request: Request, user: User, id: Id):
    """Return how many images a deletion takes along, and leaves orphan."""
    # the checks of the deletion: who may delete this document, and whether
    # its links allow it (a main waypoint, the only route of an outing...)
    validated = {'id': id}
    return serve_read(
        request,
        user,
        [
            typed_values(validated),
            validate_document_type,
            validate_document,
            validate_requestor,
        ],
        read_images_of_deletion,
        permission='authenticated',
    )


images_of_deletion.permission = 'authenticated'
images_of_deletion.described = True

# read by the route inventory of the contract tests (routes.txt)
for _endpoint in (
    deleted_documents,
    deleted_document,
    orphan_images,
    broken_embeds,
    broken_links,
    external_links,
    document_external_links,
    link_suggestions,
    document_link_suggestions,
    link_suggestion_stats,
    site_addresses,
    missing_accesses,
    duplicate_images,
):
    _endpoint.permission = 'moderator'
    # described in the OpenAPI document (see web.openapi)
    _endpoint.described = True

# their answers, for the OpenAPI document (web.openapi.document_responses)
for _endpoint, _schema in (
    (deleted_documents, moderation.DeletedDocuments),
    (deleted_document, moderation.DeletedDocument),
    (orphan_images, moderation.OrphanImages),
    (broken_embeds, moderation.BrokenEmbeds),
    (broken_links, moderation.BrokenLinks),
    (external_links, ExternalLinks),
    (document_external_links, DocumentExternalLinks),
    (link_suggestions, LinkSuggestions),
    (document_link_suggestions, DocumentLinkSuggestions),
    (link_suggestion_stats, LinkSuggestionStats),
    (site_addresses, moderation.SiteAddresses),
    (document_link, moderation.DocumentLink),
    (missing_accesses, MissingAccesses),
    (access_suggestions, AccessSuggestions),
    (duplicate_images, moderation.DuplicateImages),
    (images_of_deletion, moderation.DeletionImages),
):
    _endpoint.response_schema = _schema
