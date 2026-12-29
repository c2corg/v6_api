import functools
from itertools import combinations
from operator import and_

from sqlalchemy import case, func, literal_column, select
from sqlalchemy.orm import aliased, load_only
from sqlalchemy.sql.expression import column, or_, text, union

from c2corg_api.config import asbool
from c2corg_api.models import DBSession
from c2corg_api.models.area import Area
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.association import Association
from c2corg_api.models.common.attributes import (
    activities,
    public_transportation_ratings,
)
from c2corg_api.models.common.fields_route import fields_route
from c2corg_api.models.document import Document, DocumentGeometry, DocumentLocale
from c2corg_api.models.hidden_fields import hidden_fields
from c2corg_api.models.outing import Outing
from c2corg_api.models.route import (
    ROUTE_TYPE,
    ArchiveRoute,
    ArchiveRouteLocale,
    Route,
    RouteLocale,
)
from c2corg_api.models.utils import get_mid_point
from c2corg_api.models.waypoint import WAYPOINT_TYPE, Waypoint
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.schemas.area import area_listing_schema
from c2corg_api.schemas.base import body_validator
from c2corg_api.schemas.route import RouteCreateSchema, RouteUpdateSchema, route_schema
from c2corg_api.search.advanced_search import (
    get_all_filtered_docs,
    get_filtered_docs_page,
)
from c2corg_api.views import (
    get_best_locale,
    set_default_geom_from_associations,
    to_json_dict,
)
from c2corg_api.views.document import (
    LIMIT_DEFAULT,
    LIMIT_MAX,
    NUM_RECENT_OUTINGS,
    collection_get,
    create_document,
    make_validator_create,
    make_validator_update,
    put_document,
    read_document,
)
from c2corg_api.views.document_associations import get_first_column
from c2corg_api.views.document_info import document_info
from c2corg_api.views.document_listings import get_documents_for_ids
from c2corg_api.views.document_preview import document_preview
from c2corg_api.views.document_schemas import (
    recent_outing_documents_config,
    route_documents_config,
    route_schema_adaptor,
)
from c2corg_api.views.document_version import document_version
from c2corg_api.views.resource import write
from c2corg_api.views.validation import (
    validate_associations,
    validate_id,
)
from c2corg_api.web.responses.users import Null

validate_route_create = make_validator_create(fields_route, 'activities', activities)
validate_route_update = make_validator_update(fields_route, 'activities', activities)
validate_associations_create = functools.partial(
    validate_associations, ROUTE_TYPE, True
)
validate_associations_update = functools.partial(
    validate_associations, ROUTE_TYPE, False
)


def validate_main_waypoint(is_on_create, request, **kwargs):
    """Check that the document given as main waypoint is also listed as association."""
    doc = request.validated if is_on_create else request.validated.get('document', {})
    main_waypoint_id = doc.get('main_waypoint_id', None)

    if not main_waypoint_id:
        return

    associations = request.validated.get('associations', None)
    if associations:
        linked_waypoints = associations.get('waypoints', [])
        for linked_wp in linked_waypoints:
            if linked_wp['document_id'] == main_waypoint_id:
                # there is an association for the main waypoint
                return

    # no association found
    request.errors.add(
        'body', 'main_waypoint_id', 'no association to the main waypoint'
    )


def validate_required_associations(request, **kwargs):
    missing_waypoint = False

    associations = request.validated.get('associations', None)
    if not associations:
        missing_waypoint = True
    else:
        linked_waypoints = associations.get('waypoints', [])
        if not linked_waypoints:
            missing_waypoint = True

    if missing_waypoint:
        request.errors.add(
            'body', 'associations.waypoints', 'at least one waypoint required'
        )


@write(
    validators=[
        body_validator(RouteCreateSchema),
        validate_route_create,
        validate_associations_create,
        validate_required_associations,
        functools.partial(validate_main_waypoint, True),
    ],
    permission='authenticated',
    json=True,
)
def create_route(request):
    linked_waypoints = request.validated.get('associations', {}).get('waypoints', [])
    return create_document(
        request,
        route_schema,
        before_add=functools.partial(set_default_geometry, linked_waypoints),
        after_add=init_linked_attributes,
        after_associations=rate_with_saved_accesses,
    )


@write(
    validators=[
        body_validator(RouteUpdateSchema),
        validate_id,
        validate_route_update,
        validate_associations_update,
        validate_required_associations,
        functools.partial(validate_main_waypoint, False),
    ],
    permission='authenticated',
    json=True,
)
def update_route(request):
    return put_document(
        request,
        Route,
        route_schema,
        before_update=update_default_geometry,
        after_update=update_linked_attributes,
        after_associations=rate_with_saved_accesses,
    )


def rate_with_saved_accesses(route):
    """Update the public transportation rating of a route, once its links are saved."""
    # its waypoints are saved after the route itself: `update_linked_attributes`
    # does not see those (un)linked by this save, and it is not called when
    # nothing else changes
    DBSession.flush()
    update_pt_rating(route)


def list_routes(request):
    return collection_get(request, ROUTE_TYPE, route_documents_config)


def get_route(request):
    return read_document(
        request,
        route_documents_config,
        route_schema,
        clazz_locale=RouteLocale,
        adapt_schema=route_schema_adaptor,
        include_maps=True,
        set_custom_associations=set_recent_outings,
    )


def set_recent_outings(route, lang):
    """Set last 10 outings on the given route."""
    recent_outing_ids = get_first_column(
        DBSession.query(Outing.document_id, Outing.date_end)
        .filter(Outing.redirects_to.is_(None))
        .join(Association, Outing.document_id == Association.child_document_id)
        .filter(Association.parent_document_id == route.document_id)
        .distinct()
        .order_by(Outing.date_end.desc())
        .limit(NUM_RECENT_OUTINGS)
        .all()
    )

    total = (
        DBSession.query(Outing.document_id)
        .filter(Outing.redirects_to.is_(None))
        .join(Association, Outing.document_id == Association.child_document_id)
        .filter(Association.parent_document_id == route.document_id)
        .distinct()
        .count()
    )

    route.associations['recent_outings'] = get_documents_for_ids(
        recent_outing_ids, lang, recent_outing_documents_config, total
    )


def get_route_version(request):
    return document_version(
        request,
        ArchiveRoute,
        ROUTE_TYPE,
        ArchiveRouteLocale,
        route_schema,
        route_schema_adaptor,
    )


def get_route_info(request):
    return document_info(request, route_documents_config)


def get_route_preview(request):
    return document_preview(request, route_documents_config)


# Update all route public transportation rating.
#
# Request:
# `GET` `/update_public_transportation_rating?waypoint_extrapolation=...`
#
#
# Parameters:
# `waypoint_extrapolation=true` (optional; `false`, `no`, `0`... turn it off)
# extrapolate starting and ending points
# allows to reset public_transportation_rating values
# set to true by default


@write(permission='moderator', json=False)
def update_public_transportation_ratings(request):
    # a query parameter is a string: 'false' must turn the extrapolation off
    waypoint_extrapolation = asbool(
        request.params.get('waypoint_extrapolation', 'true')
    )
    update_all_pt_rating(waypoint_extrapolation)


def list_reachable_routes(request):
    """Return the reachable routes and their total.

    Returns a list of object {documents: Route[], total: Integer} ->
    documents: routes reachable within offset and limit
    total: number of documents returned by query,
    without offset and limit.
    """
    validated = request.validated

    meta_params = {
        'offset': validated.get('offset', 0),
        # capped as the other listings: each page loads its routes and their
        # associations from the database
        'limit': min(validated.get('limit', LIMIT_DEFAULT), LIMIT_MAX),
        'lang': validated.get('lang'),
    }

    query, count = build_reachable_route_query(request.GET, meta_params)

    # route, areas in results: the query is the page already
    results = [] if query is None else query.all()

    areas_id = set()
    for _route, areas in results:
        if areas is None:
            continue
        for area in areas:
            area_id = area.get('document_id')
            if area_id is not None:
                areas_id.add(area_id)

    areas_objects = DBSession.query(Area).filter(Area.document_id.in_(areas_id)).all()

    areas_map = {area.document_id: area for area in areas_objects}

    routes = []
    for route, areas in results:
        json_areas = []
        if areas is None:
            areas = []

        for area in areas:
            area_obj = areas_map.get(area.get('document_id'))
            if area_obj:
                json_areas.append(to_json_dict(area_obj, area_listing_schema))

        # assign JSON areas to the route
        route.areas = json_areas
        wp_dict = to_json_dict(route, route_schema, True)
        routes.append(wp_dict)

    return {'documents': routes, 'total': count}


def set_default_geometry(linked_waypoints, route, user_id):
    """Set the default geometry of a new route.

    When creating a new route, set the default geometry to the middle point
    of a given track, if not to the geometry of the associated main waypoint
    (if a main waypoint is set), otherwise to the centroid of the convex hull
    of all associated waypoints.
    """
    if route.geometry is not None and route.geometry.geom is not None:
        # default geometry already set
        return

    if route.geometry is not None and route.geometry.geom_detail is not None:
        # track is given, obtain a default point from the track
        route.geometry.geom = get_mid_point(route.geometry.geom_detail)
    elif route.main_waypoint_id:
        _set_default_geom_from_main_wp(route)

    set_default_geom_from_associations(route, linked_waypoints)


def _set_default_geom_from_main_wp(route):
    main_wp_point = _get_default_geom_from_main_wp(route)
    if main_wp_point is not None:
        route.geometry = DocumentGeometry(geom=main_wp_point)


def _get_default_geom_from_main_wp(route):
    return (
        DBSession.query(DocumentGeometry.geom)
        .filter(DocumentGeometry.document_id == route.main_waypoint_id)
        .scalar()
    )


def update_default_geometry(route, route_in):
    geometry = route.geometry
    geometry_in = route_in.geometry

    if geometry_in is None:
        # new payload does not have geometry => copy old geometry
        route_in.geometry = route.geometry
    elif geometry_in.geom is None and geometry is not None:
        # else, both geometry is set, but new geometry dos not have
        # geom attribute => copy old geom attribute
        geometry_in.geom = geometry.geom


def main_waypoint_has_changed(route, old_main_waypoint_id):
    return old_main_waypoint_id != route.main_waypoint_id


def init_linked_attributes(route, user_id):
    check_title_prefix(route, create=True)


def update_linked_attributes(route, update_types, user_id):
    check_title_prefix(route)
    update_pt_rating(route)


def check_title_prefix(route, create=False):
    """Update the title prefix when the main waypoint changes.

    The field `main_waypoint_id` indicates the main waypoint of a
    route. If given, the title of this waypoint is cached in
    RouteLocale.title_prefix. This method takes care of setting this field.
    """
    if route.main_waypoint_id is None and not create:
        # no main waypoint is set, set the `title_prefix` to ''
        set_title_prefix(route, '')
    else:
        # otherwise get the main waypoint locales and select the "best"
        # waypoint locale for each route locale. E.g. for a route locale in
        # "fr", we also try to get the waypoint locale in "fr" (if not the
        # "next" locale).
        waypoint_locales = (
            DBSession.query(DocumentLocale)
            .filter(DocumentLocale.document_id == route.main_waypoint_id)
            .options(load_only(DocumentLocale.lang, DocumentLocale.title))
            .all()
        )
        waypoint_locales_index = {locale.lang: locale for locale in waypoint_locales}

        set_route_title_prefix(route, waypoint_locales, waypoint_locales_index)


def set_route_title_prefix(route, waypoint_locales, waypoint_locales_index):
    """Set the `title_prefix` of all locales of the given route.

    Sets the `title_prefix` of all locales of the given route using the
    provided waypoint locales.
    """
    if len(waypoint_locales) == 1:
        set_title_prefix(route, waypoint_locales[0].title)
    else:
        for locale in route.locales:
            waypoint_locale = get_best_locale(waypoint_locales_index, locale.lang)
            set_title_prefix_for_ids(
                [locale.id], waypoint_locale.title if waypoint_locale else ''
            )


def set_title_prefix(route, title):
    """Set the given title as `prefix_title` for all locales of the given route."""
    set_title_prefix_for_ids([locale.id for locale in route.locales], title)


def set_title_prefix_for_ids(ids, title):
    """Set the given title as `prefix_title` of the given route locales.

    Set the given title as `prefix_title` for all route locales with
    the given ids.
    """
    DBSession.query(RouteLocale).filter(RouteLocale.id.in_(ids)).update(
        {RouteLocale.title_prefix: title}, synchronize_session=False
    )


def update_all_pt_rating(waypoint_extrapolation=True):
    """Update the public transportation rating of every route.

    Update the public transportation rating of every routes
    based on linked waypoints
    Warning: this is a very heavy request to run, check logs levels before use:
    - avoid debug/info level for python
    - avoir all level for postgresql (prefer log_statement = 'ddl').
    """
    route_type = text("'" + ROUTE_TYPE + "'")
    waypoint_type = text("'" + WAYPOINT_TYPE + "'")

    # Get all routes parent of an access waypoint
    parent_routes = (
        DBSession.query(Association.parent_document_id.label('route_id'))
        .filter(Association.parent_document_type == route_type)
        .filter(Association.child_document_type == waypoint_type)
        .join(Waypoint, Waypoint.document_id == Association.child_document_id)
        .filter(Waypoint.waypoint_type == 'access')
        .subquery()
    )
    # Get all routes children of an access waypoint
    children_routes = (
        DBSession.query(Association.child_document_id.label('route_id'))
        .filter(Association.child_document_type == route_type)
        .filter(Association.parent_document_type == waypoint_type)
        .join(Waypoint, Waypoint.document_id == Association.parent_document_id)
        .filter(Waypoint.waypoint_type == 'access')
        .subquery()
    )
    # Merge all routes
    routes = (
        DBSession.query(Route)
        .select_from(union(parent_routes.select(), children_routes.select()).subquery())
        .join(Route, Route.document_id == column('route_id'))
        .all()
    )

    for route in routes:
        update_pt_rating(route, waypoint_extrapolation)

    return True


def update_pt_rating(route, waypoint_extrapolation=True):
    """Update the public transportation rating of a route.

    Update public transportation rating
    based on provided ending and starting waypoints
    If none are provided, an extrapolation can be done.
    """
    # one at a time for a route, the accesses read after the lock: else, of two
    # accesses linked at the same time, the rating would miss one
    DBSession.execute(
        select(Route.document_id)
        .where(Route.document_id == route.document_id)
        .with_for_update(key_share=True)
    )
    accesses = _get_linked_waypoints_pt_ratings(route) if waypoint_extrapolation else []
    public_transportation_rating = compute_pt_rating(route, accesses)

    DBSession.query(Route).filter(Route.document_id == route.document_id).update(
        {Route.public_transportation_rating: public_transportation_rating},
        synchronize_session=False,
    )


def compute_pt_rating(route, accesses):
    """Return the public transportation rating of a route, from its accesses.

    The command compute_route_ratings computes it for the routes saved before.
    """
    # a route that does not show it (slacklining) keeps none, as a save
    # leaves it (see models.hidden_fields)
    if 'public_transportation_rating' in hidden_fields(route)[0]:
        return None
    starting_waypoints, ending_waypoints = _find_starting_and_ending_points(
        accesses, route.route_types
    )
    return _pt_rating(starting_waypoints, ending_waypoints, route.route_types)


def _get_linked_waypoints_pt_ratings(route):
    """Get all linked waypoints linked to a route."""
    waypoint_type = text("'" + WAYPOINT_TYPE + "'")

    linked_access_waypoints = (
        DBSession.query(Waypoint)
        .select_from(Association)
        .filter(
            or_(
                Association.parent_document_id == route.document_id,
                Association.child_document_id == route.document_id,
            )
        )
        .filter(
            or_(
                Association.child_document_type == waypoint_type,
                Association.parent_document_type == waypoint_type,
            )
        )
        .join(
            Waypoint,
            or_(
                Waypoint.document_id == Association.child_document_id,
                Waypoint.document_id == Association.parent_document_id,
            ),
        )
        .filter(Waypoint.waypoint_type == 'access')
        .all()
    )
    return linked_access_waypoints


def _find_starting_and_ending_points(waypoints, route_types):
    """Find the starting and ending waypoints of a route.

    Extrapolation of starting and ending waypoints
    based on the followed rules:
    - for crossings : with the two most distant access waypoints
    Calculates the distance between all pairs of points
    using shapely's distance() method
    and returns the pair with the maximum distance.
    - for loops : with all the access waypoints
    - for others route type :
    only if a single access waypoint is linked to the route.
    """
    if route_types and bool(
        set(['loop', 'loop_hut', 'return_same_way']) & set(route_types)
    ):
        return waypoints, []
    elif (
        route_types
        and bool(set(['traverse', 'raid', 'expedition']) & set(route_types))
        and len(waypoints) >= 2
    ):
        if len(waypoints) == 2:
            return [waypoints[0]], [waypoints[1]]
        # Initialize variables to store
        # the most distant points and their distance
        # (the first two if they are all at the same place)
        max_dist = 0
        most_distant_points = waypoints[0], waypoints[1]

        # Generate combinations of points
        point_combinations = combinations(waypoints, 2)

        # Iterate through combinations to find the most distant points
        for w1, w2 in point_combinations:
            dist = w1.geometry.distance(w1.geometry.geom, w2.geometry.geom)
            if dist > max_dist:
                max_dist = dist
                most_distant_points = (w1, w2)

        return [most_distant_points[0]], [most_distant_points[1]]
    elif len(waypoints) == 1:
        return [waypoints[0]], []
    else:
        return [], []


def _pt_rating(starting_waypoints, ending_waypoints, route_types):
    """Compute the public transportation rating of a route.

    Take best public transportation rating value of each array
    (starting_waypoint and ending_waypoints)
    and keep the worst of the two values
    If no waypoint is provided, assume default service (unknown).
    """
    #  If no starting point is provided
    if len(starting_waypoints) == 0:
        return 'unknown service'

    # Function to convert rating to its index in the enum
    def rating_index(rating):
        if rating is None:
            return public_transportation_ratings.index('unknown service')
        return public_transportation_ratings.index(rating)

    # Function to get the best rating between two ratings
    def best_rating(rating1, rating2):
        return public_transportation_ratings[
            min(rating_index(rating1), rating_index(rating2))
        ]

    # Function to get the worst rating between two ratings
    def worst_rating(rating1, rating2):
        return public_transportation_ratings[
            max(rating_index(rating1), rating_index(rating2))
        ]

    # Initialize variables to hold best ratings
    best_starting_rating = 'no service'
    best_ending_rating = 'no service'

    # Iterate through starting waypoints
    for waypoint in starting_waypoints:
        best_starting_rating = best_rating(
            best_starting_rating, waypoint.public_transportation_rating
        )

    # Return the best starting rating if it's not a crossing
    if not (
        route_types and bool(set(['traverse', 'raid', 'expedition']) & set(route_types))
    ):
        return best_starting_rating

    # If no ending point is provided
    if len(ending_waypoints) == 0:
        return 'unknown service'

    # Iterate through ending waypoints
    for waypoint in ending_waypoints:
        best_ending_rating = best_rating(
            best_ending_rating, waypoint.public_transportation_rating
        )

    # Return the worst of the two ratings
    return worst_rating(best_starting_rating, best_ending_rating)


def build_reachable_route_query(params, meta_params):
    """Build the reachable routes query from params and meta params.

    Build the query based on params and meta params.
    this includes every filters on route,
    as well as offset + limit, sort, bbox...
    returns the page (offset, limit) of the routes reachable
    (can be accessible by public transports), filtered with params,
    and their total.
    """
    # ElasticSearch filters, sorts and pages: the database query only loads
    # the routes of the page
    all_filtered_routes_reachable_ids, total_hits = get_filtered_docs_page(
        params, meta_params, get_routes_reachable_ids(), ROUTE_TYPE
    )

    if not all_filtered_routes_reachable_ids:
        return None, total_hits

    # The order of ids within all_filtered_routes_reachable_ids order matters
    # since a sort may have been applied by ES

    ordering_case = case(
        {doc_id: idx for idx, doc_id in enumerate(all_filtered_routes_reachable_ids)},
        value=Route.document_id,
    )

    # Querying database with the ids from ES, mainting the order with the case
    # explicit aliases of the joined documents: the documents table of the
    # route stays unaliased, for its GROUP BY
    area = aliased(Area, flat=True)
    access = aliased(Waypoint, flat=True)
    query = (
        DBSession.query(
            Route,
            func.jsonb_agg(
                func.distinct(
                    func.jsonb_build_object(
                        literal_column("'document_id'"), area.document_id
                    )
                )
            ).label('areas'),
        )
        .filter(Route.document_id.in_(all_filtered_routes_reachable_ids))
        .join(
            Association,
            or_(
                Route.document_id == Association.child_document_id,
                Route.document_id == Association.parent_document_id,
            ),
        )
        .join(AreaAssociation, AreaAssociation.document_id == Route.document_id)
        .join(area, area.document_id == AreaAssociation.area_id)
        .join(
            access,
            and_(
                or_(
                    access.document_id == Association.child_document_id,
                    access.document_id == Association.parent_document_id,
                ),
                access.waypoint_type == 'access',
            ),
        )
        .join(WaypointStoparea, WaypointStoparea.waypoint_id == access.document_id)
        # the primary keys of both tables of the model (documents and the
        # table of the type): PostgreSQL refuses their other columns otherwise
        .group_by(Document.document_id, Route.document_id)
        .order_by(ordering_case)
    )

    return query, total_hits


def build_reachable_route_query_with_waypoints(params, meta_params):
    """Build the reachable routes query, with waypoints.

    Build the query based on params and meta params.
    this includes every filters on route,
    as well as offset + limit, sort, bbox...
    returns a list of routes reachable
    (accessible by common transports), filtered with params.
    """
    all_filtered_routes_reachable_ids, total_hits = get_all_filtered_docs(
        params, meta_params, get_routes_reachable_ids(), ROUTE_TYPE
    )

    if total_hits == 0:
        return None, 0

    # The order of ids within all_filtered_routes_reachable_ids order matters
    # since a sort may have been applied by ES

    ordering_case = case(
        {doc_id: idx for idx, doc_id in enumerate(all_filtered_routes_reachable_ids)},
        value=Route.document_id,
    )

    # then query database with the ids from ES
    # explicit aliases of the joined documents: the documents table of the
    # route stays unaliased, for its GROUP BY
    area = aliased(Area, flat=True)
    access = aliased(Waypoint, flat=True)
    query = (
        DBSession.query(
            Route,
            func.jsonb_agg(
                func.distinct(
                    func.jsonb_build_object(
                        literal_column("'document_id'"), area.document_id
                    )
                )
            ).label('areas'),
            func.jsonb_agg(
                func.distinct(
                    func.jsonb_build_object(
                        literal_column("'document_id'"), access.document_id
                    )
                )
            ).label('waypoints'),
        )
        .select_from(Association)
        .join(
            Route,
            and_(
                or_(
                    Route.document_id == Association.child_document_id,
                    Route.document_id == Association.parent_document_id,
                ),
                Route.document_id.in_(all_filtered_routes_reachable_ids),
            ),
        )
        .join(AreaAssociation, AreaAssociation.document_id == Route.document_id)
        .join(area, area.document_id == AreaAssociation.area_id)
        .join(
            access,
            and_(
                or_(
                    access.document_id == Association.child_document_id,
                    access.document_id == Association.parent_document_id,
                ),
                access.waypoint_type == 'access',
            ),
        )
        .join(WaypointStoparea, WaypointStoparea.waypoint_id == access.document_id)
        # the primary keys of both tables of the model (documents and the
        # table of the type): PostgreSQL refuses their other columns otherwise
        .group_by(Document.document_id, Route.document_id)
        .order_by(ordering_case)
    )

    return query, total_hits


def get_routes_reachable_ids():
    """Get the ids of the routes with an access waypoint near a stop area."""
    # the ids only, through both directions of the associations: a join on
    # an OR of the two columns cannot use their indexes
    association = Association.__table__
    routes = Route.__table__
    waypoints = Waypoint.__table__
    stopareas = WaypointStoparea.__table__

    def route_ids(route_id, waypoint_id):
        return (
            select(route_id)
            .select_from(
                association.join(routes, routes.c.document_id == route_id)
                .join(waypoints, waypoints.c.document_id == waypoint_id)
                .join(stopareas, stopareas.c.waypoint_id == waypoints.c.document_id)
            )
            .where(waypoints.c.waypoint_type == 'access')
        )

    query = union(
        route_ids(association.c.child_document_id, association.c.parent_document_id),
        route_ids(association.c.parent_document_id, association.c.child_document_id),
    )
    return {route_id for (route_id,) in DBSession.execute(query)}


# its answer, for the OpenAPI document (web.openapi.document_responses)
update_public_transportation_ratings.response_schema = Null
