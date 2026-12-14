import datetime
import logging
import math
from itertools import batched

from sqlalchemy import func
from sqlalchemy.orm import aliased, joinedload
from sqlalchemy.sql.elements import literal
from sqlalchemy.sql.expression import and_, or_, union

from c2corg_api.models import document_locale_types, document_types, es_sync
from c2corg_api.models.area import Area
from c2corg_api.models.article import ARTICLE_TYPE, Article
from c2corg_api.models.association import Association, AssociationLog
from c2corg_api.models.association_views import (
    WaypointsForOutingsView,
    WaypointsForRoutesView,
)
from c2corg_api.models.document import Document, DocumentGeometry, DocumentLocale
from c2corg_api.models.document_history import DocumentVersion, HistoryMetaData
from c2corg_api.models.es_sync import ESDeletedDocument, ESDeletedLocale
from c2corg_api.models.favourite import FavouriteLog
from c2corg_api.models.outing import OUTING_TYPE, Outing
from c2corg_api.models.route import ROUTE_TYPE, Route
from c2corg_api.models.user import User
from c2corg_api.models.user_profile import USERPROFILE_TYPE
from c2corg_api.models.utils import chunked_query, windowed_query
from c2corg_api.models.waypoint import WAYPOINT_TYPE
from c2corg_api.scripts.es.es_batch import ElasticBatch
from c2corg_api.search import (
    elasticsearch_config,
    index_name,
    search_documents,
    sync_status,
)
from c2corg_api.views.document_listings import add_load_for_profiles

log = logging.getLogger(__name__)

# The change timestamps (`written_at`, `deleted_at`...) are the PostgreSQL
# `now()` of the writing transaction: its START time. A transaction that
# started before a sync but commits after it gets a timestamp older than the
# `last_update` saved by that sync, and no later sync would see it: the
# document would never be (un)indexed. Re-reading a window before
# `last_update` catches those late commits; (re)indexing and deleting are
# idempotent, so reading a change twice is harmless. 10 minutes is well above
# the request timeout (120 s) of the API.
SYNC_OVERLAP = datetime.timedelta(minutes=10)


def sync_es(session, batch_size=1000):
    # the progress is the one of the indices (search/sync_status.py); the
    # database only gives the time
    database_update, date_now = es_sync.get_status(session)
    last_update = sync_status.get_last_update()
    if last_update is None and database_update:
        # indices filled before the progress moved into them: start once from
        # the database row, which they were synced with
        log.warning(
            'No sync progress in the indices, starting from the database one '
            f'({database_update})'
        )
        last_update = database_update
    log.info(f'Last update time: {last_update}')

    if not last_update:
        raise Exception(
            'No last update time, run `fill_index` to do an '
            'initial import into ElasticSearch'
        )

    since = last_update - SYNC_OVERLAP

    # get all documents that have changed since the last update
    changed_documents = (
        get_changed_documents(session, since)
        + get_changed_users(session, since)
        + get_changed_documents_for_associations(session, since)
        + get_deleted_locale_documents(session, since)
        + get_favourite_routes(session, since)
    )
    log.info(f'Number of changed documents: {len(changed_documents)}')
    if changed_documents:
        sync_documents(session, changed_documents, batch_size)

    # get list of documents deleted since the last update
    deleted_documents = get_deleted_documents(session, since)
    log.info(f'Number of deleted documents: {len(deleted_documents)}')
    if deleted_documents:
        sync_deleted_documents(session, deleted_documents, batch_size)

    sync_status.set_last_update(date_now)
    log.info('Sync has finished')


def get_changed_documents(session, last_update):
    """Get the documents that have changed since the last update.

    Returns a list of (document_id, document_type) tuples ordered by document_type.
    """
    # TODO if there are many changed documents getting all ids is not very
    # efficient. stop in that case and prompt to run `fill_index` manually?
    return (
        session.query(Document.document_id, Document.type)
        .join(DocumentVersion, Document.document_id == DocumentVersion.document_id)
        .join(
            HistoryMetaData, HistoryMetaData.id == DocumentVersion.history_metadata_id
        )
        .filter(HistoryMetaData.written_at >= last_update)
        .group_by(Document.document_id, Document.type)
        .order_by(Document.type)
        .all()
    )


def get_changed_users(session, last_update):
    """Get the users that have changed.

    Needed to update the profile when the user name has changed.
    """
    return (
        session.query(User.id, literal(USERPROFILE_TYPE))
        .filter(User.last_modified >= last_update)
        .all()
    )


def get_changed_documents_for_associations(session, last_update):
    """Check if associations have been created/removed.

    If so return the documents that have to be updated.
    """
    associations_changed = (
        session.query(AssociationLog)
        .filter(
            or_(
                *[
                    and_(
                        AssociationLog.parent_document_type == parent_type,
                        AssociationLog.child_document_type == child_type,
                    )
                    for (parent_type, child_type) in association_types_to_check
                ]
            )
        )
        .filter(AssociationLog.written_at >= last_update)
        .exists()
    )

    if not session.query(associations_changed).scalar():
        return []

    return get_changed_routes_from_associations(session, last_update)


def get_changed_routes_from_associations(session, last_update):
    return (
        get_changed_routes_and_outings_wr(session, last_update)
        + get_changed_routes_and_outings_ww(session, last_update)
        + get_changed_outings_ro_uo(session, last_update)
        + get_changed_outings_oc(session, last_update)
        + get_changed_routes_ro(session, last_update)
    )


def get_changed_routes_and_outings_wr(session, last_update):
    """Return the routes and outings whose waypoint associations changed.

    Returns the routes when associations between waypoint and route have
    been created/removed, and the outings associated to these routes.

    E.g. when an association between waypoint W1 and route R1 is created,
    route R1 has to be updated so that W1 is listed under
    `associated_waypoints_ids`, and so have all outings associated to R1.
    """
    select_changed_routes = (
        session.query(AssociationLog.child_document_id.label('route_id'))
        .filter(
            and_(
                AssociationLog.parent_document_type == WAYPOINT_TYPE,
                AssociationLog.child_document_type == ROUTE_TYPE,
            )
        )
        .filter(AssociationLog.written_at >= last_update)
        .group_by(AssociationLog.child_document_id)
        .cte('changed_routes')
    )

    select_changed_outings = (
        session.query(Association.child_document_id.label('outing_id'))
        .select_from(select_changed_routes)
        .join(
            Association,
            and_(
                Association.parent_document_id == select_changed_routes.c.route_id,
                Association.child_document_type == OUTING_TYPE,
            ),
        )
        .group_by(Association.child_document_id)
        .cte('changed_outings')
    )

    return (
        session.query(
            select_changed_routes.c.route_id.label('document_id'),
            literal(ROUTE_TYPE).label('type'),
        )
        .select_from(select_changed_routes)
        .union(
            session.query(
                select_changed_outings.c.outing_id.label('document_id'),
                literal(OUTING_TYPE).label('type'),
            ).select_from(select_changed_outings)
        )
        .all()
    )


def get_changed_routes_and_outings_ww(session, last_update):
    """Return the routes and outings whose waypoint-waypoint links changed.

    Returns the routes and outings when associations between waypoint
    and waypoint have been created/removed.
    E.g. when an association between waypoint W1 and W2 is created,
    all routes associated to W2, all routes associated to the direct
    children of W2 and all outings associated to these routes have to be
    updated.

    For example given the following associations:
    W1 -> W2, W2 -> W3, W3 -> R1
    Route R1 has the following `associated_waypoint_ids`: W3, W2, W1

    When association W1 -> W2 is deleted, all routes linked to W2 and all
    routes linked to the direct waypoint children of W2 (in this case W3) have
    to be updated.
    After the update, `associated_waypoint_ids` of R1 is: W3, W2
    """
    select_changed_waypoints = (
        session.query(AssociationLog.child_document_id.label('waypoint_id'))
        .filter(
            and_(
                AssociationLog.parent_document_type == WAYPOINT_TYPE,
                AssociationLog.child_document_type == WAYPOINT_TYPE,
            )
        )
        .filter(AssociationLog.written_at >= last_update)
        .cte('changed_waypoints')
    )
    select_changed_waypoint_children = (
        session.query(Association.child_document_id.label('waypoint_id'))
        .select_from(select_changed_waypoints)
        .join(
            Association,
            and_(
                Association.parent_document_id
                == select_changed_waypoints.c.waypoint_id,
                Association.child_document_type == WAYPOINT_TYPE,
            ),
        )
        .cte('changed_waypoint_children')
    )

    select_all_changed_waypoints = union(
        select_changed_waypoints.select(), select_changed_waypoint_children.select()
    ).cte('all_changed_waypoints')

    select_changed_routes = (
        session.query(Association.child_document_id.label('route_id'))
        .select_from(select_all_changed_waypoints)
        .join(
            Association,
            and_(
                Association.parent_document_id
                == select_all_changed_waypoints.c.waypoint_id,
                Association.child_document_type == ROUTE_TYPE,
            ),
        )
        .group_by(Association.child_document_id)
        .cte('changed_routes')
    )

    select_changed_outings = (
        session.query(Association.child_document_id.label('outing_id'))
        .select_from(select_changed_routes)
        .join(
            Association,
            and_(
                Association.parent_document_id == select_changed_routes.c.route_id,
                Association.child_document_type == OUTING_TYPE,
            ),
        )
        .group_by(Association.child_document_id)
        .cte('changed_outings')
    )

    select_changed_routes_and_outings = union(
        session.query(
            select_changed_routes.c.route_id.label('document_id'),
            literal(ROUTE_TYPE).label('type'),
        ).select_from(select_changed_routes),
        session.query(
            select_changed_outings.c.outing_id.label('document_id'),
            literal(OUTING_TYPE).label('type'),
        ).select_from(select_changed_outings),
    ).cte('changed_routes_and_outings')

    return (
        session.query(
            select_changed_routes_and_outings.c.document_id,
            select_changed_routes_and_outings.c.type,
        )
        .select_from(select_changed_routes_and_outings)
        .all()
    )


def get_changed_outings_ro_uo(session, last_update):
    """Return the outings whose route or user associations changed.

    Returns the outings when associations between outing and route, or
    between outing and user have been created/removed.

    E.g. when an association between outing O1 and route R1 is created,
    outing O1 has to be updated so that all waypoints associated to R1 are
    listed under `associated_waypoints_ids`, and so that R1 is listed under
    `associated_routes_ids`.
    """
    return (
        session.query(
            AssociationLog.child_document_id.label('outing_id'),
            literal(OUTING_TYPE).label('type'),
        )
        .filter(
            or_(
                and_(
                    AssociationLog.parent_document_type == ROUTE_TYPE,
                    AssociationLog.child_document_type == OUTING_TYPE,
                ),
                and_(
                    AssociationLog.parent_document_type == USERPROFILE_TYPE,
                    AssociationLog.child_document_type == OUTING_TYPE,
                ),
            )
        )
        .filter(AssociationLog.written_at >= last_update)
        .group_by('outing_id', 'type')
        .all()
    )


def get_changed_routes_ro(session, last_update):
    """Return the routes whose outing associations changed.

    The route is indexed with its popularity, which counts its outings
    (see `popularity`).
    """
    return (
        session.query(
            AssociationLog.parent_document_id.label('route_id'),
            literal(ROUTE_TYPE).label('type'),
        )
        .filter(
            and_(
                AssociationLog.parent_document_type == ROUTE_TYPE,
                AssociationLog.child_document_type == OUTING_TYPE,
            )
        )
        .filter(AssociationLog.written_at >= last_update)
        .group_by('route_id', 'type')
        .all()
    )


def get_changed_outings_oc(session, last_update):
    """Return the outings whose article associations changed.

    E.g. when an association between outing O1 and article C1 is created,
    outing O1 has to be updated so that C1 is listed under
    `associated_articles_ids`. The outing is the parent of the association.
    """
    return (
        session.query(
            AssociationLog.parent_document_id.label('outing_id'),
            literal(OUTING_TYPE).label('type'),
        )
        .filter(
            and_(
                AssociationLog.parent_document_type == OUTING_TYPE,
                AssociationLog.child_document_type == ARTICLE_TYPE,
            )
        )
        .filter(AssociationLog.written_at >= last_update)
        .group_by('outing_id', 'type')
        .all()
    )


def get_deleted_locale_documents(session, last_update):
    """Return the ids of documents that had locales deleted since the last update."""
    return (
        session.query(ESDeletedLocale.document_id, ESDeletedLocale.type)
        .filter(ESDeletedLocale.deleted_at >= last_update)
        .group_by(ESDeletedLocale.document_id, ESDeletedLocale.type)
        .all()
    )


def get_deleted_documents(session, last_update):
    """Return the ids of documents deleted since the last update."""
    return (
        session.query(ESDeletedDocument.document_id, ESDeletedDocument.type)
        .filter(ESDeletedDocument.deleted_at >= last_update)
        .all()
    )


def get_favourite_routes(session, last_update):
    """Return the routes added to or removed from favourites since the last update."""
    # only the routes have the users having them in favourites in the index
    return (
        session.query(FavouriteLog.document_id, FavouriteLog.document_type)
        .filter(FavouriteLog.written_at >= last_update)
        .filter(FavouriteLog.document_type == ROUTE_TYPE)
        .all()
    )


def sync_documents(session, changed_documents, batch_size):
    client = elasticsearch_config['client']
    batch = ElasticBatch(client, batch_size)
    with batch:
        docs_per_type = get_documents_per_type(changed_documents)
        add_dependent_documents(session, docs_per_type)
        for doc_type, document_ids in docs_per_type.items():
            if document_ids:
                docs = get_documents(session, doc_type, batch_size, document_ids)
                create_search_documents(session, doc_type, docs, batch, batch_size)


def sync_deleted_documents(session, deleted_documents, batch_size):
    client = elasticsearch_config['client']
    batch = ElasticBatch(client, batch_size)
    n = 0
    with batch:
        for document_id, doc_type in deleted_documents:
            batch.add(
                {
                    '_index': index_name(doc_type),
                    '_id': document_id,
                    'id': document_id,
                    '_op_type': 'delete',
                }
            )
            n += 1
    log.info(f'Removed {n} document(s)')


def add_dependent_documents(session, docs_per_type):
    add_routes_for_waypoints(session, docs_per_type)


def add_routes_for_waypoints(session, docs_per_type):
    """Add the routes that have one of the waypoints as main waypoints."""
    changed_waypoint_ids = docs_per_type.get(WAYPOINT_TYPE, [])
    if not changed_waypoint_ids:
        return

    linked_route_ids = [
        row[0]
        for row in session.query(Route.document_id)
        .filter(Route.main_waypoint_id.in_(changed_waypoint_ids))
        .all()
    ]

    route_ids = docs_per_type.setdefault(ROUTE_TYPE, set())
    route_ids.update(linked_route_ids)


def get_documents_per_type(changed_documents):
    docs_per_type = {}
    for document_id, doc_type in changed_documents:
        docs = docs_per_type.setdefault(doc_type, set())
        docs.add(document_id)
    return docs_per_type


def get_documents(
    session, doc_type, batch_size, document_ids=None, ignore_redirects=False
):
    clazz = document_types[doc_type]
    locales_clazz = document_locale_types[doc_type]

    base_query = session.query(clazz)
    if ignore_redirects:
        base_query = base_query.filter(clazz.redirects_to.is_(None))

    locale_fields = [locales_clazz.title]
    if clazz == Route:
        locale_fields.append(locales_clazz.title_prefix)
    if clazz == Article:
        # their text is searched
        locale_fields += [locales_clazz.summary, locales_clazz.description]

    base_query = base_query.options(
        joinedload(clazz.locales.of_type(locales_clazz)).load_only(*locale_fields)
    ).options(
        joinedload(clazz.geometry).load_only(
            DocumentGeometry.lon_lat, DocumentGeometry.has_geom_detail
        )
    )

    if clazz != Area:
        # the titles of the areas are searched (search/context.py): one more query
        # for the whole batch, not one per document
        base_query = base_query.options(
            joinedload(clazz._areas)
            .load_only(Area.document_id)
            .selectinload(Area.locales)
            .load_only(DocumentLocale.title)
        )

    if clazz == Route:
        base_query = base_query.options(
            joinedload(Route.associated_waypoints_ids).load_only(
                WaypointsForRoutesView.waypoint_ids
            )
        )

    if clazz == Outing:
        base_query = base_query.options(
            joinedload(Outing.associated_waypoints_ids).load_only(
                WaypointsForOutingsView.waypoint_ids
            )
        )

    base_query = add_load_for_profiles(base_query, clazz)

    if document_ids:
        # the documents changed since the last sync: query only those
        return chunked_query(base_query, Document.document_id, document_ids, batch_size)
    # all the documents (fill_index): the windows cover only the documents of the
    # type (else every type would walk the windows of the whole documents table)
    window_where = [Document.type == doc_type]
    if ignore_redirects:
        window_where.append(Document.redirects_to.is_(None))
    return windowed_query(base_query, Document.document_id, batch_size, window_where)


# The popularity of a waypoint and a route, a factor of the score of a text search
# (search/__init__.py): 1 + POPULARITY_STEP per power of ten of outings, at most
# POPULARITY_MAX (reached with 315 outings). Small: with the weights of the quality
# and of the type (1.23 together) it must not let a longer title beat an exact
# one, so the ratio stays under 1.3. It is computed
# when the document is indexed: the one of a route is refreshed when an outing is
# (un)associated (`get_changed_routes_ro`), the one of a waypoint when it is indexed
# for another reason (it changes with the outings of all its routes) and by a full
# reindex.
POPULARITY_STEP = 0.02
POPULARITY_MAX = 1.05


def popularity(outing_count):
    return min(POPULARITY_MAX, 1 + POPULARITY_STEP * math.log10(1 + outing_count))


def get_outing_counts(session, doc_type, document_ids):
    """Return `{document id: number of outings}` of waypoints or routes.

    One query for all the documents. The outings of a waypoint are those of the
    routes associated to it, counted once. The documents without outing are left out.
    """
    if doc_type not in (WAYPOINT_TYPE, ROUTE_TYPE) or not document_ids:
        return {}
    outings = aliased(Association)
    count = func.count(func.distinct(outings.child_document_id))
    if doc_type == ROUTE_TYPE:
        key = outings.parent_document_id
        query = session.query(key, count).filter(
            outings.parent_document_type == ROUTE_TYPE,
            outings.child_document_type == OUTING_TYPE,
            key.in_(document_ids),
        )
    else:
        routes = aliased(Association)
        key = routes.parent_document_id
        query = (
            session.query(key, count)
            .select_from(routes)
            .join(outings, outings.parent_document_id == routes.child_document_id)
            .filter(
                routes.parent_document_type == WAYPOINT_TYPE,
                routes.child_document_type == ROUTE_TYPE,
                outings.parent_document_type == ROUTE_TYPE,
                outings.child_document_type == OUTING_TYPE,
                key.in_(document_ids),
            )
        )
    return dict(query.group_by(key).all())


def to_search_documents(session, doc_type, documents, index, batch_size=1000):
    """Yield the search documents of the documents, with their popularity.

    The outings are counted by batch of documents, not one query per document.
    """
    to_search_document = search_documents[doc_type].to_search_document
    for chunk in batched(documents, batch_size, strict=False):
        counts = get_outing_counts(
            session, doc_type, [doc.document_id for doc in chunk]
        )
        for doc in chunk:
            search_document = to_search_document(doc, index)
            if doc_type in (WAYPOINT_TYPE, ROUTE_TYPE) and not doc.redirects_to:
                search_document['popularity'] = popularity(
                    counts.get(doc.document_id, 0)
                )
            yield search_document


def create_search_documents(session, doc_type, documents, batch, batch_size=1000):
    index = index_name(doc_type)
    n = 0
    for search_document in to_search_documents(
        session, doc_type, documents, index, batch_size
    ):
        batch.add(search_document)
        n += 1
    log.info(f'Sent {n} document(s) of type {doc_type}')


# association types that require an update
association_types_to_check = {
    # needed to update waypoint ids for routes
    (WAYPOINT_TYPE, ROUTE_TYPE),
    (WAYPOINT_TYPE, WAYPOINT_TYPE),
    # needed to update waypoint ids for outings (+ the 2 types above)
    # also needed to update route ids for outings
    (ROUTE_TYPE, OUTING_TYPE),
    # needed to update user ids for outings
    (USERPROFILE_TYPE, OUTING_TYPE),
    # needed to update article ids for outings
    (OUTING_TYPE, ARTICLE_TYPE),
}


def requires_updates(association):
    association_type = (
        association.parent_document_type,
        association.child_document_type,
    )
    return association_type in association_types_to_check
