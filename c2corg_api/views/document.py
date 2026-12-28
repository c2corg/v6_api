import logging
from functools import partial

from sqlalchemy.orm import contains_eager, joinedload, load_only, with_polymorphic
from sqlalchemy.orm.exc import StaleDataError

import c2corg_api.views.document_associations as doc_associations
from c2corg_api import caching
from c2corg_api.caching import (
    LISTING_TOTAL_EXPIRATION,
    cache_document_cooked,
    cache_document_detail,
    cache_listing_total,
    get_or_create,
)
from c2corg_api.httpexceptions import (
    HTTPBadRequest,
    HTTPConflict,
    HTTPForbidden,
    HTTPGone,
    HTTPNotFound,
)
from c2corg_api.models import DBSession
from c2corg_api.models.area import AREA_TYPE
from c2corg_api.models.area_association import get_areas, update_areas_for_document
from c2corg_api.models.association import create_associations, synchronize_associations
from c2corg_api.models.cache_version import (
    get_cache_key,
    update_cache_version,
    update_cache_version_associations,
)
from c2corg_api.models.document import (
    ArchiveDocument,
    ArchiveDocumentGeometry,
    ArchiveDocumentLocale,
    Document,
    DocumentLocale,
    UpdateType,
    get_available_langs,
    set_available_langs,
)
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.models.es_sync import ESDeletedDocument
from c2corg_api.models.feed import (
    update_feed_document_create,
    update_feed_document_update,
)
from c2corg_api.models.hidden_fields import clear_hidden_fields
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.topo_map import MAP_TYPE
from c2corg_api.models.topo_map_association import get_maps, update_maps_for_document
from c2corg_api.schemas.area import area_listing_schema
from c2corg_api.schemas.topo_map import topo_map_listing_schema
from c2corg_api.search import advanced_search
from c2corg_api.search.notify_sync import notify_es_syncer
from c2corg_api.views import etag_cache, set_best_locale, to_json_dict
from c2corg_api.views.document_listings import (
    add_load_for_locales,
    add_load_for_profiles,
    get_documents,
)
from c2corg_api.views.forum import rename_topics, topic_texts
from c2corg_api.views.license import get_license
from c2corg_api.views.markdown import (
    check_text_lengths,
    update_field_links,
    update_text_references,
)
from c2corg_api.views.validation import (
    association_permission_checker,
    association_permission_removal_checker,
    check_duplicate_locales,
    check_required_fields,
)

log = logging.getLogger(__name__)

# the routes reachable by public transport (see itinevert_search_documents)
ITINEVERT_PARAM = 'itv'

# the maximum number of documents that can be returned in a request (the map
# of the waypoints asks for that many in its view)
LIMIT_MAX = 500

# the default limit value (how much documents are returned at once in a
# listing request)
LIMIT_DEFAULT = 30

# the number of recent outings that are included for waypoint and routes
NUM_RECENT_OUTINGS = 10

# page offset limit by ElasticSearch
ES_MAX_RESULT_WINDOW = 10000


def raise_not_found(document_id):
    """Raise the error of a missing document: 410 Gone if it was deleted, else 404."""
    # es_deleted_documents keeps every deleted document id, and loses it when the
    # document is restored: a page of a deleted document is then dropped by the
    # search engines instead of retried as a broken link
    if DBSession.get(ESDeletedDocument, document_id) is not None:
        raise HTTPGone('document deleted')
    raise HTTPNotFound('document not found')


def get_document_for_cooking(clazz, document_id, lang, clazz_locale=None):
    """Get a document with a single locale for cooking.

    Get a document with a single locale
    this locale may not be the one requested, if this one doesn't exists
    in this case, the lang returned is given by lang_priority.
    """
    document_query = (
        DBSession.query(clazz)
        .filter(clazz.document_id == document_id)
        .options(joinedload(clazz.geometry))
    )
    document_query = add_load_for_locales(document_query, clazz, clazz_locale)
    document_query = add_load_for_profiles(document_query, clazz)
    document = document_query.first()

    if not document:
        raise_not_found(document_id)

    set_best_locale([document], lang)

    return document


def update_document(
    document,
    document_in,
    request,
    before_update=None,
    after_update=None,
    manage_versions=None,
    after_associations=None,
):
    user_id = request.authenticated_userid

    # remember the current version numbers of the document
    old_versions = document.get_versions()

    if before_update:
        before_update(document, document_in)

    # the comment topics are titled from the document: updated if it changes
    old_topic_texts = topic_texts(document)

    # update the document with the input document
    document.update(document_in)
    clear_hidden_fields(document)

    if manage_versions:
        manage_versions(document, old_versions)

    try:
        DBSession.flush()
    except StaleDataError as e:
        raise HTTPConflict('concurrent modification') from e

    # when flushing the session, SQLAlchemy automatically updates the
    # version numbers in case attributes have changed. by comparing with
    # the old version numbers, we can check if only figures or only locales
    # have changed.
    (update_types, changed_langs) = document.get_update_type(old_versions)

    if update_types:
        # A new version needs to be created and persisted
        update_version(
            document,
            user_id,
            request.validated['message'],
            update_types,
            changed_langs,
        )

        if document.type != AREA_TYPE and UpdateType.GEOM in update_types:
            update_areas_for_document(document, reset=True)

        if document.type != MAP_TYPE and UpdateType.GEOM in update_types:
            update_maps_for_document(document, reset=True)

        if after_update:
            after_update(document, update_types, user_id=user_id)

        rename_topics(request, document, old_topic_texts)

        update_cache_version(document)

    associations = request.validated.get('associations', None)
    if associations:
        check_association_add = association_permission_checker(request)
        check_association_remove = association_permission_removal_checker(request)

        added_associations, removed_associations = synchronize_associations(
            document,
            associations,
            user_id,
            check_association_add=check_association_add,
            check_association_remove=check_association_remove,
        )
        # before the cache versions, as `after_update`: the rows are locked in
        # the same order as when an association is changed alone
        if after_associations and (added_associations or removed_associations):
            after_associations(document)

    if update_types or associations:
        # update search index
        notify_es_syncer(request.registry.queue_config)
        update_feed_document_update(document, user_id, update_types)
    if associations and (removed_associations or added_associations):
        update_cache_version_associations(added_associations, removed_associations)

    return update_types


def create_new_version(document, user_id, written_at=None):
    if not user_id:
        raise ValueError('a new version needs a user id')
    archive = document.to_archive()
    archive_locales = document.get_archive_locales()
    archive_geometry = document.get_archive_geometry()

    meta_data = HistoryMetaData(
        comment='creation', user_id=user_id, written_at=written_at
    )
    versions = []
    for locale in archive_locales:
        version = DocumentVersion(
            document_id=document.document_id,
            lang=locale.lang,
            document_archive=archive,
            document_locales_archive=locale,
            document_geometry_archive=archive_geometry,
            history_metadata=meta_data,
        )
        versions.append(version)

    DBSession.add(archive)
    DBSession.add_all(archive_locales)
    DBSession.add(meta_data)
    DBSession.add_all(versions)
    DBSession.flush()
    update_text_references(document.locales, user_id)
    update_field_links([document], user_id)


def update_version(document, user_id, comment, update_types, changed_langs):
    if not user_id:
        raise ValueError('a new version needs a user id')
    if not update_types:
        raise ValueError('a new version needs update types')

    # flush pending changes first: it updates the version numbers that
    # the archives below copy. Callers that change the document without
    # flushing (protect, merge) used to get this flush as a side effect
    # of a query run by the permission checks.
    DBSession.flush()

    meta_data = HistoryMetaData(comment=comment, user_id=user_id)
    archive = _get_document_archive(document, update_types)
    geometry_archive = _get_geometry_archive(document, update_types)

    langs = _get_langs_to_update(document, update_types, changed_langs)
    locale_versions = []
    for lang in langs:
        locale = document.get_locale(lang)
        locale_archive = _get_locale_archive(locale, changed_langs)

        version = DocumentVersion(
            document_id=document.document_id,
            lang=locale.lang,
            document_archive=archive,
            document_geometry_archive=geometry_archive,
            document_locales_archive=locale_archive,
            history_metadata=meta_data,
        )
        locale_versions.append(version)

    DBSession.add(archive)
    DBSession.add(meta_data)
    DBSession.add_all(locale_versions)
    DBSession.flush()
    # the locales whose text changed (none for a merge, a protection...)
    update_text_references(
        (locale for locale in document.locales if locale.lang in changed_langs),
        user_id,
    )
    # the address fields (the site of a hut...): kept as they are when unchanged
    update_field_links([document], user_id)


def add_unchanged_version(document, user_id, comment, langs):
    """Add a version of the given locales, the document unchanged (e.g. restored)."""
    # the version points to the current archives, as the versions of the
    # locales that an update leaves unchanged
    meta_data = HistoryMetaData(comment=comment, user_id=user_id)
    archive = _get_document_archive(document, [])
    geometry_archive = _get_geometry_archive(document, [])
    versions = [
        DocumentVersion(
            document_id=document.document_id,
            lang=lang,
            document_archive=archive,
            document_geometry_archive=geometry_archive,
            document_locales_archive=_get_locale_archive(document.get_locale(lang), []),
            history_metadata=meta_data,
        )
        for lang in langs
    ]
    DBSession.add(meta_data)
    DBSession.add_all(versions)
    DBSession.flush()
    # a restored locale lost its embeds with its row (its links were not
    # added now: no date)
    update_text_references(
        (locale for locale in document.locales if locale.lang in langs),
        record_new=False,
    )
    update_field_links([document], record_new=False)


def _get_document_archive(document, update_types):
    if UpdateType.FIGURES in update_types:
        # the document has changed, create a new archive version
        archive = document.to_archive()
    else:
        # the document has not changed, load the previous archive version
        archive = (
            DBSession.query(ArchiveDocument)
            .filter(
                ArchiveDocument.version == document.version,
                ArchiveDocument.document_id == document.document_id,
            )
            .one()
        )
    return archive


def _get_geometry_archive(document, update_types):
    if not document.geometry:
        return None
    elif UpdateType.GEOM in update_types:
        # the geometry has changed, create a new archive version
        archive = document.geometry.to_archive()
    else:
        # the geometry has not changed, load the previous archive version
        archive = (
            DBSession.query(ArchiveDocumentGeometry)
            .filter(
                ArchiveDocumentGeometry.version == document.geometry.version,
                ArchiveDocumentGeometry.document_id == document.document_id,
            )
            .one()
        )
    return archive


def _get_langs_to_update(document, update_types, changed_langs):
    if UpdateType.GEOM not in update_types and UpdateType.FIGURES not in update_types:
        # if the figures or geometry have no been changed, only update the
        # locales that have been changed
        return changed_langs
    else:
        # if the figures or geometry have been changed, update all locales
        return [locale.lang for locale in document.locales]


def _get_locale_archive(locale, changed_langs):
    if locale.lang in changed_langs:
        # create new archive version for this locale
        locale_archive = locale.to_archive()
    else:
        # the locale has not changed, use the old archive version
        locale_archive = (
            DBSession.query(ArchiveDocumentLocale)
            .filter(
                ArchiveDocumentLocale.version == locale.version,
                ArchiveDocumentLocale.document_id == locale.document_id,
                ArchiveDocumentLocale.lang == locale.lang,
            )
            .one()
        )
    return locale_archive


def validate_document_for_type(
    document, request, fields, type_field, valid_type_values, updating
):
    """Check that all required fields are given."""
    document_type = document.get(type_field)

    if not document_type:
        # can't do the validation without the type (an error was already added
        # when validating the Colander schema)
        return

    if type_field == 'activities':
        # for routes the required fields depend on the assigned activities of
        # a route. but because currently all activities have the same required
        # fields, we can simply take the required fields of the first
        # activity. if this is going to change in the future the fields for
        # activities would have to be taken into account.
        document_type = document_type[0]

    if document_type not in valid_type_values:
        request.errors.add('body', type_field, f'invalid value: {document_type}')
        return

    fields_req = fields.get(document_type)['required']
    validate_document(document, request, fields_req, updating)


def validate_document(document, request, fields, updating):
    """Check that all required fields are given."""
    check_required_fields(document, fields, request, updating)
    check_duplicate_locales(document, request)


def make_validator_create(fields, type_field=None, valid_type_values=None):
    """Return a validator function used for the creation of documents."""
    if type_field is None or valid_type_values is None:

        def f(request, **kwargs):
            document = request.validated
            if document:
                validate_document(document, request, fields, updating=False)
    else:

        def f(request, **kwargs):
            document = request.validated
            if document:
                validate_document_for_type(
                    document,
                    request,
                    fields,
                    type_field,
                    valid_type_values,
                    updating=False,
                )

    return f


def make_validator_update(fields, type_field=None, valid_type_values=None):
    """Return a validator function used for updating documents."""
    if type_field is None or valid_type_values is None:

        def f(request, **kwargs):
            document = request.validated.get('document')
            if document:
                validate_document(document, request, fields, updating=True)
    else:

        def f(request, **kwargs):
            document = request.validated.get('document')
            if document:
                validate_document_for_type(
                    document,
                    request,
                    fields,
                    type_field,
                    valid_type_values,
                    updating=True,
                )

    return f


# The logic of the document writes, as functions of the request (#2512).


def create_document(
    request,
    schema,
    before_add=None,
    after_add=None,
    allow_anonymous=False,
    after_associations=None,
):
    """Create the document of a request; return its id."""
    document = insert_document(
        request,
        request.validated,
        schema,
        before_add,
        after_add,
        allow_anonymous,
        after_associations,
    )
    return {'document_id': document.document_id}


def insert_document(
    request,
    document_in,
    schema,
    before_add=None,
    after_add=None,
    allow_anonymous=False,
    after_associations=None,
):
    """Insert a document with its version, areas, maps and associations."""
    if (
        allow_anonymous
        and document_in.get('anonymous')
        and request.registry.anonymous_user_id
    ):
        user_id = request.registry.anonymous_user_id
    else:
        user_id = request.authenticated_userid

    check_text_lengths(document_in)
    document = schema.objectify(document_in)
    document.document_id = None
    clear_hidden_fields(document)

    if before_add:
        before_add(document, user_id)

    DBSession.add(document)
    DBSession.flush()

    create_new_version(document, user_id)

    if document.type != AREA_TYPE:
        update_areas_for_document(document, reset=False)

    if document.type != MAP_TYPE:
        update_maps_for_document(document, reset=False)

    if after_add:
        after_add(document, user_id=user_id)

    if document_in.get('associations', None):
        check_association = association_permission_checker(
            request, skip_outing_check=document.type == OUTING_TYPE
        )

        added_associations = create_associations(
            document,
            document_in['associations'],
            user_id,
            check_association=check_association,
        )
        if after_associations:
            after_associations(document)
        update_cache_version_associations(added_associations, [], document.document_id)

    update_feed_document_create(document, user_id)

    notify_es_syncer(request.registry.queue_config)
    return document


def put_document(
    request,
    clazz,
    schema,
    clazz_locale=None,
    before_update=None,
    after_update=None,
    after_associations=None,
):
    """Update the document of a request, if its versions are current."""
    id = request.validated['id']
    check_text_lengths(request.validated['document'])
    document_in = schema.objectify(request.validated['document'])
    check_document_id(id, document_in.document_id)

    # get the current version of the document
    document = get_document(clazz, id, clazz_locale=clazz_locale)

    if document.redirects_to:
        raise HTTPBadRequest('can not update merged document')
    if document.protected and not request.has_permission('moderator'):
        raise HTTPForbidden('No permission to change a protected document')

    check_versions(document, document_in)

    update_document(
        document,
        document_in,
        request,
        before_update,
        after_update,
        after_associations=after_associations,
    )

    return {}


def get_document(clazz, id, clazz_locale=None, lang=None):
    """Get a document with one locale or with all locales.

    Get a document with either a single locale (if `lang is given)
    or with all locales.
    If no document exists for the given id, a `HTTPNotFound` exception is
    raised (`HTTPGone` for a deleted document).
    """
    if not lang:
        document_query = (
            DBSession.query(clazz)
            .filter(clazz.document_id == id)
            .options(joinedload(clazz.geometry))
        )
        document_query = add_load_for_locales(document_query, clazz, clazz_locale)
        document_query = add_load_for_profiles(document_query, clazz)
        document = document_query.first()
    else:
        locales_type = (
            with_polymorphic(DocumentLocale, clazz_locale)
            if clazz_locale
            else DocumentLocale
        )
        locales_attr = clazz.locales
        locales_type_eager = (
            locales_attr.of_type(clazz_locale) if clazz_locale else locales_attr
        )

        document_query = (
            DBSession.query(clazz)
            .join(locales_type)
            .filter(clazz.document_id == id)
            .filter(DocumentLocale.lang == lang)
            .options(joinedload(clazz.geometry))
            .options(contains_eager(locales_type_eager, alias=locales_type))
        )
        document_query = add_load_for_profiles(document_query, clazz)
        document = document_query.first()

        if not document:
            # the requested locale might not be available, try to get the
            # document without locales
            document_query = (
                DBSession.query(clazz)
                .filter(clazz.document_id == id)
                .options(joinedload(clazz.geometry))
            )
            document_query = add_load_for_profiles(document_query, clazz)
            document = document_query.first()

            if document:
                # explicitly set `locales` to an empty list so that they
                # are no lazy loaded
                document.locales = []
                # also detach the document from the session, so that the
                # empty list is not persisted
                DBSession.expunge(document)

    if not document:
        raise_not_found(id)

    return document


def check_document_id(id, document_id):
    """Check that the URL id matches the document_id of the body.

    Checks that the id given in the URL ("/waypoints/{id}") matches
    the document_id given in the request body.
    """
    if id != document_id:
        raise HTTPBadRequest('id in the url does not match document_id in request body')


def check_versions(document, document_in):
    """Check that the passed-in versions match the database.

    Check that the passed-in document, geometry and all passed-in
    locales have the same version as the current document, geometry and
    locales in the database.
    If not (that is the document has changed), a `HTTPConflict` exception
    is raised.
    """
    if document.version != document_in.version:
        raise HTTPConflict('version of document has changed')
    for locale_in in document_in.locales:
        locale = document.get_locale(locale_in.lang)
        if locale:
            if locale.version != locale_in.version:
                raise HTTPConflict(f"version of locale '{locale.lang}' has changed")
    if document.geometry and document_in.geometry:
        if document.geometry.version != document_in.geometry.version:
            raise HTTPConflict('version of geometry has changed')


# The logic of the document reads, as functions (#2512).


# TODO: remove doc_type, it's in documents_config
def collection_get(request, doc_type, documents_config, listing_filter=None):
    """Return a page of the documents of a type, searched or from the database.

    `listing_filter`: for the listing without search parameters only (not
    the search), a `(name, condition)` on its documents, see
    `search_documents_paginated`.
    """
    validated = request.validated
    meta_params = {
        'offset': validated.get('offset', 0),
        'limit': min(validated.get('limit', LIMIT_DEFAULT), LIMIT_MAX),
        'lang': validated.get('lang'),
    }

    if meta_params['offset'] + meta_params['limit'] > ES_MAX_RESULT_WINDOW:
        # ES does not process requests where offset + limit is greater
        # than 10000, see:
        # https://www.elastic.co/guide/en/elasticsearch/reference/master/search-request-from-size.html
        raise HTTPBadRequest('offset + limit greater than 10000')

    if ITINEVERT_PARAM in request.GET and doc_type == ROUTE_TYPE:
        # the routes reachable by public transport, of a search in cache
        search_documents = itinevert_search_documents(request, meta_params)
    elif advanced_search.contains_search_params(request.GET):
        # search with ElasticSearch
        search_documents = advanced_search.get_search_documents(
            request.GET, meta_params, doc_type
        )
    else:
        # if no search parameters, directly load documents from the db
        search_documents = partial(
            search_documents_paginated,
            meta_params,
            doc_type,
            listing_filter=listing_filter,
        )

    return get_documents(documents_config, meta_params, search_documents)


def itinevert_search_documents(request, meta_params):
    """Return a function searching the routes reachable by public transport.

    The routes of a search of /itinevert/reachable in cache (`itv`:
    `origin,date`), filtered and sorted with the other parameters:
    the routes whose time on site covers their duration, then the routes of
    an unknown duration (which cannot be checked). `origin,date,oneway`: the
    routes reached by the outbound, the return another day.
    """
    # imported here: the itinevert search imports the navitia views, which
    # import the route views, which import this module
    from datetime import date

    from c2corg_api.itinevert.search import cached_route_ids

    parts = request.GET[ITINEVERT_PARAM].split(',')
    try:
        origin, day = parts[0], date.fromisoformat(parts[1])
        if parts[2:] not in ([], ['oneway']):
            raise ValueError
    except IndexError, ValueError:
        raise HTTPBadRequest('invalid itv: origin,date[,oneway]') from None
    one_way = parts[2:] == ['oneway']
    params = {k: v for k, v in request.GET.items() if k != ITINEVERT_PARAM}

    def search_documents(_, __):
        fitting, unknown = cached_route_ids(origin, day, one_way)
        return _two_groups_page(params, meta_params, fitting, unknown)

    return search_documents


def _two_groups_page(params, meta_params, first_ids, then_ids):
    """Return a page of two groups of documents, filtered and sorted in ES.

    The documents of the second group come after all the ones of the first.
    """
    offset, limit = meta_params['offset'], meta_params['limit']

    def page(ids, page_offset, page_limit):
        if not ids:
            return [], 0
        return advanced_search.get_filtered_docs_page(
            params,
            {**meta_params, 'offset': page_offset, 'limit': page_limit},
            ids,
            ROUTE_TYPE,
        )

    first, first_total = page(first_ids, offset, limit)
    then, then_total = page(then_ids, max(0, offset - first_total), limit - len(first))
    return [*first, *then], first_total + then_total


def search_documents_paginated(
    meta_params, doc_type, base_query, base_total_query, listing_filter=None
):
    """Return a batch of document ids with the given `offset` and `limit`.

    `listing_filter`: a `(name, condition)` the documents must meet; the name
    tells the cached total of the filtered listing from the others.
    """
    # The total of a listing without search parameters only depends on the
    # document type. Counting reads the whole table (about 1 s for the
    # images, asked by every home page), so it is cached for a few minutes:
    # a slightly stale total only changes the number of pages.
    offset = meta_params['offset']
    limit = meta_params['limit']
    filter_name = 'all'
    if listing_filter is not None:
        filter_name, condition = listing_filter
        base_query = base_query.filter(condition)
        base_total_query = base_total_query.filter(condition)
    documents = (
        base_query.options(
            load_only(Document.document_id, Document.type, Document.version)
        )
        .slice(offset, offset + limit)
        .limit(limit)
        .all()
    )
    total = get_or_create(
        cache_listing_total,
        f'{doc_type}-{filter_name}-{caching.CACHE_VERSION}',
        base_total_query.count,
        expiration_time=LISTING_TOTAL_EXPIRATION,
    )

    document_ids = [doc.document_id for doc in documents]

    return document_ids, total


def read_document(
    request,
    document_config,
    schema,
    clazz_locale=None,
    adapt_schema=None,
    include_maps=False,
    include_areas=True,
    set_custom_associations=None,
    set_custom_fields=None,
    custom_cache_key=None,
):
    """Return a document in a language, cached, with its associations."""
    id = request.validated['id']
    lang = request.validated.get('lang')
    editing_view = request.GET.get('e', '0') != '0'
    cook = request.validated.get('cook')

    if cook and lang:
        raise HTTPBadRequest("You can't use cook service with explicit lang query")

    if cook and editing_view:
        raise HTTPBadRequest("You can't use cook service with edition mode")

    if cook:
        lang = cook

    cache = cache_document_cooked if cook else cache_document_detail

    def create_response():
        return document_in_lang(
            id,
            lang,
            document_config.clazz,
            schema,
            editing_view,
            clazz_locale,
            adapt_schema,
            include_maps,
            include_areas,
            set_custom_associations,
            set_custom_fields,
            cook_locale=cook,
        )

    if not editing_view:
        cache_key = get_cache_key(
            id,
            lang,
            document_type=document_config.document_type,
            custom_cache_key=custom_cache_key,
        )

        if cache_key:
            # set and check the etag: if the etag value provided in the
            # request equals the current etag, return 'NotModified'
            etag_cache(request, cache_key)

            return get_or_create(cache, cache_key, create_response)

    # don't cache if requesting a document for editing
    return create_response()


def document_in_lang(
    id,
    lang,
    clazz,
    schema,
    editing_view,
    clazz_locale=None,
    adapt_schema=None,
    include_maps=True,
    include_areas=True,
    set_custom_associations=None,
    set_custom_fields=None,
    cook_locale=False,
):
    """Return a document in a language, with its associations, areas and maps."""
    if cook_locale:
        document = get_document_for_cooking(
            clazz, id, clazz_locale=clazz_locale, lang=lang
        )
    else:
        document = get_document(clazz, id, clazz_locale=clazz_locale, lang=lang)

    if document.redirects_to:
        return {
            'redirects_to': document.redirects_to,
            'available_langs': get_available_langs(document.redirects_to),
        }

    set_available_langs([document])

    set_associations(document, lang, editing_view)

    if not editing_view and set_custom_associations:
        set_custom_associations(document, lang)

    if not editing_view and include_areas:
        set_areas(document, lang)

    if include_maps:
        set_maps(document, lang)

    if set_custom_fields:
        set_custom_fields(document)

    if adapt_schema:
        schema = adapt_schema(schema, document)

    doc_dict = to_json_dict(
        document, schema, with_special_locales_attrs=True, cook_locale=cook_locale
    )
    doc_dict['license'] = get_license(document.type, doc_dict)
    return doc_dict


def set_associations(document, lang, editing_view):
    """Set the associations of a document."""
    document.associations = doc_associations.get_associations(
        document, lang, editing_view
    )


def set_maps(document, lang):
    """Set the maps of a document."""
    topo_maps = get_maps(document, lang)
    document.maps = [to_json_dict(m, topo_map_listing_schema) for m in topo_maps]


def set_areas(document, lang):
    """Set the areas of a document."""
    areas = get_areas(document, lang)
    document.areas = [to_json_dict(m, area_listing_schema) for m in areas]
