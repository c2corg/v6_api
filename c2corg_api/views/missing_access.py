"""The routes, huts and climbing sites without access, and the ones to suggest."""

# Read from the database at each request: nothing is stored nor kept up to date
# when a document changes, but the documents a moderator told need no access
# (DismissedMissingAccess).
#
# A route has an access when one of its waypoints is an access. The access of its
# hut is not enough, nor that of another waypoint: the route does not always start
# there, and its public transport rating is computed from its own accesses only.
# These accesses are suggested first. A route whose main waypoint is a climbing
# site needs none: it is reached through the site, where the access is missing.
# A hut or a climbing site has an access when one is linked to it, whichever is
# the parent. The access of a climbing site is that of its sectors too.
# The tracks of the outings of a route tell where it starts: the access near them
# is suggested first, and without any, one may have to be created.
#
# The list is for the moderators. The editors get the suggestions for the document
# being edited (`suggest_accesses`), saved or not: the tracks of its outings only
# name an access, never where they start, which can be the home of their author,
# nor the outings without access.

from collections import Counter

from geoalchemy2.functions import (
    ST_Y,
    ST_AsGeoJSON,
    ST_Distance,
    ST_DWithin,
    ST_EndPoint,
    ST_Force2D,
    ST_GeometryN,
    ST_IsEmpty,
    ST_MakePoint,
    ST_NumGeometries,
    ST_SetSRID,
    ST_StartPoint,
    ST_Transform,
)
from sqlalchemy import Integer, and_, exists, func, literal, or_, select, true, union
from sqlalchemy.dialects.postgresql import ARRAY, aggregate_order_by, insert
from sqlalchemy.orm import aliased

from c2corg_api.models import DBSession
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.association import Association
from c2corg_api.models.document import Document, DocumentGeometry
from c2corg_api.models.missing_access import REASON_MAX_LENGTH, DismissedMissingAccess
from c2corg_api.models.outing import OUTING_TYPE, Outing
from c2corg_api.models.route import ROUTE_TYPE, Route
from c2corg_api.models.waypoint import WAYPOINT_TYPE, Waypoint
from c2corg_api.schemas.base import Schema, body_validator
from c2corg_api.schemas.types import Int, Str
from c2corg_api.views.document_trash import _user, _users
from c2corg_api.views.link_suggestions import _titled, _titles, count_by_range
from c2corg_api.views.resource import write
from c2corg_api.web.responses import Empty

LIMIT_DEFAULT = 30
LIMIT_MAX = 100
# the accesses suggested for a document: those of its waypoints, then the nearest
# ones, within this distance. The UI shows three of the nearest, the others when
# asked.
SUGGESTIONS_OF_WAYPOINTS = 3
SUGGESTIONS_NEAREST = 6
SUGGESTIONS_MAX_KM = 20
# the tracks of the last outings of a route, and how far from an access they can
# start. On the routes that have an access, the one most tracks are near is theirs
# for 84 % (as at 300 m); 16 % have no track near any access.
TRACKS_PER_ROUTE = 10
TRACK_MAX_METERS = 1000
# the outings given when none of their tracks is near an access
OUTINGS_WITHOUT_ACCESS = 3
# stands for the id of a document being edited, when it is not a saved route
EDITED = 0

# the sites whose access is the one of their routes; a waterfall is a climbing
# site for the ice climbing routes only. The indoor ones are not listed: they
# have an address, and no route.
WATERFALL = 'waterfall'
CLIMBING_SITES = ('climbing_outdoor', 'climbing_indoor', WATERFALL)
LISTED_WAYPOINTS = ('hut', 'climbing_outdoor', WATERFALL)

ROUTES = 'routes'
HUTS = 'huts'
CLIMBING_SITES_KIND = 'climbing_sites'

# the tables alone: the mapped classes add the table of the documents
_documents = Document.__table__
_outings = Outing.__table__
_routes = Route.__table__
_waypoints = Waypoint.__table__


def _accesses():
    documents = _documents.alias()
    return (
        select(_waypoints.c.document_id)
        .join(documents, documents.c.document_id == _waypoints.c.document_id)
        .where(
            _waypoints.c.waypoint_type == 'access', documents.c.redirects_to.is_(None)
        )
        .cte('accesses')
    )


def _missing_routes(activity=None):
    """Return the conditions of the routes without access."""
    accesses = _accesses()
    main_waypoints = _waypoints.alias()
    conditions = [
        _documents.c.type == ROUTE_TYPE,
        # the slacklines have none, most often
        _routes.c.activities != ['slacklining'],
        ~exists().where(
            Association.child_document_id == _documents.c.document_id,
            Association.parent_document_id == accesses.c.document_id,
        ),
        # the access is the one of the site, listed itself without one
        ~exists().where(
            main_waypoints.c.document_id == _routes.c.main_waypoint_id,
            main_waypoints.c.waypoint_type.in_(CLIMBING_SITES),
            or_(
                main_waypoints.c.waypoint_type != WATERFALL,
                _routes.c.activities.contains(['ice_climbing']),
            ),
        ),
    ]
    if activity is not None:
        conditions.append(_routes.c.activities.contains([activity]))
    return conditions


def _without_access(accesses):
    """Return the conditions of a waypoint not linked to an access."""
    return [
        # two NOT EXISTS, not one with an OR (see image_orphans)
        ~exists().where(
            Association.child_document_id == _documents.c.document_id,
            Association.parent_document_id == accesses.c.document_id,
        ),
        ~exists().where(
            Association.parent_document_id == _documents.c.document_id,
            Association.child_document_id == accesses.c.document_id,
        ),
    ]


def _missing_huts():
    """Return the conditions of the huts without access."""
    return [_waypoints.c.waypoint_type == 'hut', *_without_access(_accesses())]


def _missing_climbing_sites():
    """Return the conditions of the climbing sites without access."""
    accesses = _accesses()
    sites = (
        select(_waypoints.c.document_id)
        .where(_waypoints.c.waypoint_type.in_(CLIMBING_SITES))
        .cte('sites')
    )
    # whichever is the parent of the other, as for the huts
    served = (
        union(
            select(sites.c.document_id)
            .join(Association, Association.child_document_id == sites.c.document_id)
            .join(accesses, accesses.c.document_id == Association.parent_document_id),
            select(sites.c.document_id)
            .join(Association, Association.parent_document_id == sites.c.document_id)
            .join(accesses, accesses.c.document_id == Association.child_document_id),
        )
        .cte('served')
        # computed once, not for each site
        .prefix_with('MATERIALIZED')
    )
    # not an EXISTS: in the OR, the routes would be read for each waterfall
    route_documents = _documents.alias()
    ice_climbing = (
        select(_routes.c.main_waypoint_id)
        .join(route_documents, route_documents.c.document_id == _routes.c.document_id)
        .where(
            _routes.c.activities.contains(['ice_climbing']),
            _routes.c.main_waypoint_id.isnot(None),
            # not a route merged into another one
            route_documents.c.redirects_to.is_(None),
        )
    )
    return [
        or_(
            _waypoints.c.waypoint_type == 'climbing_outdoor',
            and_(
                _waypoints.c.waypoint_type == WATERFALL,
                _waypoints.c.document_id.in_(ice_climbing),
            ),
        ),
        *_without_access(accesses),
        # a sector is reached through its site
        ~exists().where(
            Association.child_document_id == _documents.c.document_id,
            Association.parent_document_id == served.c.document_id,
        ),
    ]


def list_missing_accesses(
    offset, limit, kind=ROUTES, activity=None, area=None, dismissed=False
):
    """Return the documents without access, the most used first."""
    if kind == HUTS:
        table, conditions, used_by = _waypoints, _missing_huts(), ROUTE_TYPE
    elif kind == CLIMBING_SITES_KIND:
        table, conditions, used_by = _waypoints, _missing_climbing_sites(), ROUTE_TYPE
    else:
        table, conditions, used_by = _routes, _missing_routes(activity), OUTING_TYPE
    conditions.append(_documents.c.redirects_to.is_(None))
    is_dismissed = exists().where(
        DismissedMissingAccess.document_id == _documents.c.document_id
    )
    conditions.append(is_dismissed if dismissed else ~is_dismissed)
    source = _documents.join(table, table.c.document_id == _documents.c.document_id)
    # for the area filter: those of the list without it
    ranges = _ranges(source, conditions) if not offset else None
    if area is not None:
        conditions.append(
            _documents.c.document_id.in_(
                select(AreaAssociation.document_id).where(
                    AreaAssociation.area_id == area
                )
            )
        )
    uses = (
        select(func.count())
        .where(
            Association.parent_document_id == _documents.c.document_id,
            Association.child_document_type == used_by,
        )
        .correlate(_documents)
        .scalar_subquery()
    )
    total = DBSession.execute(
        select(func.count()).select_from(source).where(*conditions)
    ).scalar()
    rows = DBSession.execute(
        select(_documents.c.document_id, uses.label('uses'))
        .select_from(source)
        .where(*conditions)
        .order_by(uses.desc(), _documents.c.document_id.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    ids = [row.document_id for row in rows]
    tracks = _outing_tracks(ids) if kind == ROUTES else []
    without_access = _outings_without_access(tracks)
    outing_ids = [i for shown in without_access.values() for i in shown]
    dates = _outing_dates(outing_ids)
    titles = _titles([*ids, *outing_ids])
    activities = _activities(ids) if kind == ROUTES else {}
    geometries = _geometries(ids)
    suggestions = _suggested_accesses(ids, kind, tracks)
    dismissals = _dismissals(ids) if dismissed else {}
    return {
        'total': total,
        'ranges': ranges,
        'documents': [
            {
                **_titled(row.document_id, titles),
                'activities': activities.get(row.document_id),
                'uses': row.uses,
                'geometry': geometries.get(row.document_id),
                'suggestions': suggestions.get(row.document_id, []),
                'outings_without_access': [
                    {
                        'document_id': i,
                        'title': _titled(i, titles)['title'],
                        **dates[i],
                    }
                    for i in without_access.get(row.document_id, [])
                    # not one deleted since its track was read
                    if i in dates
                ],
                'dismissed': dismissals.get(row.document_id),
            }
            for row in rows
        ],
    }


def _ranges(source, conditions):
    """Return the ranges of the documents without access, the most documents first."""
    documents = (
        select(_documents.c.document_id)
        .select_from(source)
        .where(*conditions)
        .subquery()
    )
    return [
        {'document_id': area_id, 'title': title, 'documents': count}
        for area_id, title, count in count_by_range(documents)
    ]


def _activities(ids):
    if not ids:
        return {}
    return dict(
        DBSession.execute(
            select(_routes.c.document_id, _routes.c.activities).where(
                _routes.c.document_id.in_(ids)
            )
        ).all()
    )


def _geometries(ids):
    """Return the point of each document, as the documents give it."""
    if not ids:
        return {}
    rows = DBSession.execute(
        select(DocumentGeometry.document_id, ST_AsGeoJSON(DocumentGeometry.geom)).where(
            DocumentGeometry.document_id.in_(ids), DocumentGeometry.geom.isnot(None)
        )
    )
    return {document_id: {'geom': geom} for document_id, geom in rows}


def _origins(ids):
    """Return where each document starts, and the length of a unit there."""
    # The start of the track, or the point of the document without one.
    start = ST_StartPoint(ST_GeometryN(ST_Force2D(DocumentGeometry.geom_detail), 1))
    origin = func.coalesce(start, DocumentGeometry.geom)
    return _origins_cte(
        select(
            DocumentGeometry.document_id,
            origin.label('geom'),
            _km_per_unit(ST_Y(ST_Transform(origin, 4326))).label('km'),
        ).where(DocumentGeometry.document_id.in_(ids))
    )


def _origin_at(document_id, lon, lat):
    """Return a position as `_origins` does, for a document being edited."""
    return _origins_cte(
        select(
            literal(document_id).label('document_id'),
            ST_Transform(ST_SetSRID(ST_MakePoint(lon, lat), 4326), 3857).label('geom'),
            _km_per_unit(lat).label('km'),
        )
    )


def _km_per_unit(lat):
    # the distances in Web Mercator grow with the latitude
    return func.cos(func.radians(lat)) / 1000


def _origins_cte(query):
    return (
        query.cte('origins')
        # computed once, not for each access
        .prefix_with('MATERIALIZED')
    )


def _nearest_accesses(origins, without=()):
    """Return the nearest accesses of each origin, the nearest first."""
    # On the routes that have an access, one of the three nearest is theirs for
    # 94 % of those with a track and 87 % of all (93 % of the huts).
    accesses = _accesses()
    places = (
        select(accesses.c.document_id, DocumentGeometry.geom)
        .join(DocumentGeometry, DocumentGeometry.document_id == accesses.c.document_id)
        .where(
            DocumentGeometry.geom.isnot(None),
            accesses.c.document_id.notin_(without),
        )
        .cte('places')
        .prefix_with('MATERIALIZED')
    )
    distance = ST_Distance(places.c.geom, origins.c.geom)
    nearest = (
        select(places.c.document_id, (distance * origins.c.km).label('km'))
        .order_by(distance, places.c.document_id)
        .limit(SUGGESTIONS_NEAREST)
        .correlate(origins)
        .lateral('nearest')
    )
    return DBSession.execute(
        select(
            origins.c.document_id,
            nearest.c.document_id.label('access_id'),
            nearest.c.km,
        )
        .select_from(origins)
        .join(nearest, nearest.c.km <= SUGGESTIONS_MAX_KM)
        .order_by(origins.c.document_id, nearest.c.km, nearest.c.document_id)
    ).all()


def _access_links():
    """Return the links between the waypoints and their accesses."""
    accesses = _accesses()
    parents = select(
        Association.child_document_id.label('waypoint_id'),
        Association.parent_document_id.label('access_id'),
    )
    children = select(
        Association.parent_document_id.label('waypoint_id'),
        Association.child_document_id.label('access_id'),
    )
    # whichever is the parent, as for the huts without access
    return union(
        parents.join(
            accesses, accesses.c.document_id == Association.parent_document_id
        ),
        children.join(
            accesses, accesses.c.document_id == Association.child_document_id
        ),
    ).subquery('links')


def _accesses_of_waypoints(route_ids):
    """Return the accesses of the waypoints of each route, the nearest first."""
    of_route = aliased(Association)
    links = _access_links()
    origins = _origins(route_ids)
    km = ST_Distance(DocumentGeometry.geom, origins.c.geom) * origins.c.km
    return DBSession.execute(
        select(
            of_route.child_document_id.label('document_id'),
            links.c.access_id,
            links.c.waypoint_id,
            km.label('km'),
        )
        .join(links, links.c.waypoint_id == of_route.parent_document_id)
        .join(DocumentGeometry, DocumentGeometry.document_id == links.c.access_id)
        .outerjoin(origins, origins.c.document_id == of_route.child_document_id)
        .where(
            of_route.child_document_id.in_(route_ids),
            # not the routes linked to it
            of_route.parent_document_type == WAYPOINT_TYPE,
            DocumentGeometry.geom.isnot(None),
        )
        .order_by(km, links.c.access_id, links.c.waypoint_id)
    ).all()


def _accesses_linked_to(waypoint_ids, origins):
    """Return the accesses of these waypoints, the nearest first."""
    links = _access_links()
    query = (
        select(links.c.access_id, links.c.waypoint_id)
        .join(DocumentGeometry, DocumentGeometry.document_id == links.c.access_id)
        # not the routes: the ids are those the client gives
        .join(_waypoints, _waypoints.c.document_id == links.c.waypoint_id)
        .where(
            links.c.waypoint_id.in_(waypoint_ids),
            links.c.access_id.notin_(waypoint_ids),
            DocumentGeometry.geom.isnot(None),
        )
    )
    if origins is None:
        km = literal(None)
    else:
        query = query.join(origins, true())
        km = ST_Distance(DocumentGeometry.geom, origins.c.geom) * origins.c.km
        query = query.order_by(km)
    return DBSession.execute(
        query.add_columns(km.label('km')).order_by(
            links.c.access_id, links.c.waypoint_id
        )
    ).all()


def _outing_tracks(route_ids):
    """Return the last tracks of each route, with the accesses they are near.

    `access_id` is the one they start from, `near` all of them.
    """
    # Only the outings of a single route: with several, the track starts at the
    # first one. The access near the start, or else near the end: a track can be
    # started late, or on the way down.
    if not route_ids:
        return []
    of_route, other = aliased(Association), aliased(Association)
    track = aliased(DocumentGeometry)
    last = (
        select(
            of_route.child_document_id.label('outing_id'),
            ST_Force2D(track.geom_detail).label('geom'),
        )
        .join(track, track.document_id == of_route.child_document_id)
        .where(
            of_route.parent_document_id == _routes.c.document_id,
            of_route.child_document_type == OUTING_TYPE,
            track.geom_detail.isnot(None),
            ~ST_IsEmpty(track.geom_detail),
            ~exists().where(
                other.child_document_id == of_route.child_document_id,
                other.parent_document_type == ROUTE_TYPE,
                other.parent_document_id != of_route.parent_document_id,
            ),
        )
        .order_by(of_route.child_document_id.desc())
        .limit(TRACKS_PER_ROUTE)
        .correlate(_routes)
        .lateral('last')
    )
    ends = (
        select(
            _routes.c.document_id,
            last.c.outing_id,
            ST_StartPoint(ST_GeometryN(last.c.geom, 1)).label('start_point'),
            ST_EndPoint(ST_GeometryN(last.c.geom, ST_NumGeometries(last.c.geom))).label(
                'end_point'
            ),
        )
        .select_from(_routes)
        .join(last, true())
        .where(_routes.c.document_id.in_(route_ids))
        .cte('ends')
        # each track read once
        .prefix_with('MATERIALIZED')
    )
    near_start = _accesses_near(ends.c.start_point, ends, 'near_start')
    near_end = _accesses_near(ends.c.end_point, ends, 'near_end')
    # the nearest first
    near = func.array_cat(near_start.c.ids, near_end.c.ids, type_=ARRAY(Integer))
    return DBSession.execute(
        select(
            ends.c.document_id,
            ends.c.outing_id,
            near[1].label('access_id'),
            near.label('near'),
        )
        .select_from(ends)
        .join(near_start, true())
        .join(near_end, true())
        .where(ends.c.start_point.isnot(None))
        .order_by(ends.c.document_id, ends.c.outing_id.desc())
    ).all()


def _accesses_near(point, ends, name):
    """Return the accesses within TRACK_MAX_METERS of a point, the nearest first."""
    place, documents = aliased(DocumentGeometry), _documents.alias()
    # the distances in Web Mercator grow with the latitude
    radius = TRACK_MAX_METERS / func.cos(func.radians(ST_Y(ST_Transform(point, 4326))))
    return (
        # always a row, with null when there is none
        select(
            func.array_agg(
                aggregate_order_by(
                    place.document_id, ST_Distance(place.geom, point), place.document_id
                ),
                type_=ARRAY(Integer),
            ).label('ids')
        )
        .join(_waypoints, _waypoints.c.document_id == place.document_id)
        .join(documents, documents.c.document_id == place.document_id)
        .where(
            ST_DWithin(place.geom, point, radius),
            _waypoints.c.waypoint_type == 'access',
            documents.c.redirects_to.is_(None),
        )
        .correlate(ends)
        .lateral(name)
    )


def _outings_without_access(tracks):
    """Return the last outings of the routes with no track near an access."""
    outings, near = {}, set()
    for row in tracks:
        outings.setdefault(row.document_id, []).append(row.outing_id)
        if row.access_id:
            near.add(row.document_id)
    return {
        route_id: outing_ids[:OUTINGS_WITHOUT_ACCESS]
        for route_id, outing_ids in outings.items()
        if route_id not in near
    }


def _outing_dates(ids):
    """Return the first and the last day of each outing."""
    if not ids:
        return {}
    rows = DBSession.execute(
        select(
            _outings.c.document_id, _outings.c.date_start, _outings.c.date_end
        ).where(_outings.c.document_id.in_(ids))
    )
    return {
        document_id: {'date_start': start, 'date_end': end}
        for document_id, start, end in rows
    }


def _distances(origins, access_ids):
    """Return the distance of each (document, access), from its origin."""
    if origins is None or not access_ids:
        return {}
    place = aliased(DocumentGeometry)
    rows = DBSession.execute(
        select(
            origins.c.document_id,
            place.document_id.label('access_id'),
            (ST_Distance(place.geom, origins.c.geom) * origins.c.km).label('km'),
        )
        .select_from(origins)
        .join(place, place.document_id.in_(access_ids))
    )
    return {(row.document_id, row.access_id): row.km for row in rows}


def _suggested_accesses(ids, kind, tracks):
    """Return the accesses suggested for each document.

    Those its outings start from first, then those of the waypoints of a route,
    then the nearest ones.
    """
    if not ids:
        return {}
    # {document: {access: (distance, waypoint it is linked to)}}
    found = {document_id: {} for document_id in ids}
    origins = _origins(ids)
    if kind == ROUTES:
        for row in _accesses_of_waypoints(ids):
            _add_access_of_waypoint(found[row.document_id], row)
    for row in _nearest_accesses(origins):
        found[row.document_id].setdefault(row.access_id, (row.km, None))
    return _with_tracks(found, origins, tracks)


def _with_tracks(found, origins, tracks, without=()):
    """Return the accesses found, those the tracks are near first."""
    # A track counts for all the accesses it is near, but only the one it starts
    # from is added to those found, and comes first among as many outings.
    started = Counter(
        (row.document_id, row.access_id)
        for row in tracks
        if row.access_id and row.access_id not in without
    )
    outings = Counter(
        (row.document_id, access_id)
        for row in tracks
        for access_id in set(row.near or ())
    )
    with_track = Counter(row.document_id for row in tracks)
    # not among these ones when the route has no point, or a wrong one
    others = [pair for pair in started if pair[1] not in found[pair[0]]]
    distances = _distances(origins, {access_id for _, access_id in others})
    for document_id, access_id in others:
        km = distances.get((document_id, access_id))
        found[document_id][access_id] = (km, None)

    def most_outings_first(document_id):
        def key(access):
            pair = document_id, access['document_id']
            return -outings[pair], -started[pair]

        return key

    def tracks_read(document_id):
        # not told when none is near these accesses: an editor would know there
        # are outings without access
        is_near = any(outings[document_id, i] for i in found[document_id])
        return with_track[document_id] if is_near else 0

    described = _described(found)
    return {
        document_id: [
            {
                **access,
                'outings': outings[document_id, access['document_id']],
                'outings_with_track': tracks_read(document_id),
            }
            # the sort keeps the order of those with as many outings
            for access in sorted(accesses, key=most_outings_first(document_id))
        ]
        for document_id, accesses in described.items()
    }


def _add_access_of_waypoint(accesses, row):
    if len(accesses) < SUGGESTIONS_OF_WAYPOINTS:
        accesses.setdefault(row.access_id, (row.km, row.waypoint_id))


def suggest_accesses(position=None, waypoint_ids=(), route_id=None):
    """Return the accesses suggested for a document being edited.

    Those the outings of a saved route start from, then those of the waypoints
    linked to the document, then the nearest ones; not the accesses linked to it.
    """
    edited = EDITED if route_id is None else route_id
    origins = None if position is None else _origin_at(edited, *position)
    accesses = {}
    if waypoint_ids:
        for row in _accesses_linked_to(waypoint_ids, origins):
            _add_access_of_waypoint(accesses, row)
    if origins is not None:
        for row in _nearest_accesses(origins, without=waypoint_ids):
            accesses.setdefault(row.access_id, (row.km, None))
    tracks = [] if route_id is None else _outing_tracks([route_id])
    return _with_tracks({edited: accesses}, origins, tracks, waypoint_ids)[edited]


def _described(found):
    """Return the accesses found for each document, as the answers give them."""
    access_ids = list({i for accesses in found.values() for i in accesses})
    waypoint_ids = {w for accesses in found.values() for _, w in accesses.values() if w}
    titles = _titles([*access_ids, *waypoint_ids])
    geometries = _geometries(access_ids)
    details = _access_details(access_ids)

    def suggestion(access_id, km, waypoint_id):
        elevation, rating = details[access_id]
        waypoint = waypoint_id and _titled(waypoint_id, titles)
        return {
            'document_id': access_id,
            'title': _titled(access_id, titles)['title'],
            'elevation': elevation,
            'public_transportation_rating': rating,
            'geometry': geometries[access_id],
            'distance_km': None if km is None else round(km, 2),
            'access_of': waypoint
            and {k: waypoint[k] for k in ('document_id', 'title', 'waypoint_type')},
        }

    return {
        document_id: [
            suggestion(access_id, km, waypoint_id)
            for access_id, (km, waypoint_id) in accesses.items()
        ]
        for document_id, accesses in found.items()
    }


def _access_details(ids):
    if not ids:
        return {}
    return {
        document_id: (elevation, rating)
        for document_id, elevation, rating in DBSession.execute(
            select(
                _waypoints.c.document_id,
                _waypoints.c.elevation,
                _waypoints.c.public_transportation_rating,
            ).where(_waypoints.c.document_id.in_(ids))
        )
    }


def _dismissals(ids):
    if not ids:
        return {}
    rows = (
        DBSession.execute(
            select(DismissedMissingAccess).where(
                DismissedMissingAccess.document_id.in_(ids)
            )
        )
        .scalars()
        .all()
    )
    users = _users([row.dismissed_by for row in rows])
    return {
        row.document_id: {
            'reason': row.reason,
            'by': _user(users, row.dismissed_by),
            'at': row.dismissed_at.isoformat(),
        }
        for row in rows
    }


def read_missing_accesses(request):
    """List the routes, the huts or the climbing sites without access."""
    # `GET` `/documents/missing-access?kind=routes&activity=&area=&dismissed=
    # &offset=0&limit=30`
    validated = request.validated
    return list_missing_accesses(
        validated.get('offset') or 0,
        min(validated.get('limit') or LIMIT_DEFAULT, LIMIT_MAX),
        kind=validated.get('kind') or ROUTES,
        activity=validated.get('activity'),
        area=validated.get('area'),
        dismissed=bool(validated.get('dismissed')),
    )


def validate_place(request, **kwargs):
    """Check that a document being edited has a position or linked waypoints."""
    validated = request.validated
    if ('lon' in validated) != ('lat' in validated):
        missing = 'lat' if 'lon' in validated else 'lon'
        request.errors.add('querystring', missing, 'lon and lat go together')
    elif 'lon' not in validated and 'waypoints' not in validated:
        request.errors.add('querystring', 'lon', 'a position or waypoints are required')


def read_access_suggestions(request):
    """Suggest accesses for a document being edited, saved or not."""
    # `GET` `/documents/access-suggestions?lon=&lat=&waypoints=1,2&route=3`
    validated = request.validated
    position = (validated['lon'], validated['lat']) if 'lon' in validated else None
    route_id = validated.get('route')
    return {
        'accesses': suggest_accesses(
            position, validated.get('waypoints', ()), route_id
        ),
        # still suggested: an editor may know better, but the UI does not ask for one
        'dismissed': route_id is not None and _is_dismissed(route_id),
    }


def _is_dismissed(document_id):
    """Tell whether a moderator told that a document needs no access."""
    return DBSession.execute(
        select(exists().where(DismissedMissingAccess.document_id == document_id))
    ).scalar()


class DismissSchema(Schema):
    document_id: Int
    reason: Str(max_length=REASON_MAX_LENGTH) = None


class RestoreSchema(Schema):
    document_id: Int


def validate_document_with_access(request, **kwargs):
    """Check that the document is one that can be listed."""
    document_id = request.validated.get('document_id')
    if document_id is None:
        return
    found = DBSession.execute(
        select(_documents.c.document_id)
        .outerjoin(_waypoints, _waypoints.c.document_id == _documents.c.document_id)
        .where(
            _documents.c.document_id == document_id,
            _documents.c.redirects_to.is_(None),
            (_documents.c.type == ROUTE_TYPE)
            | and_(
                _documents.c.type == WAYPOINT_TYPE,
                _waypoints.c.waypoint_type.in_(LISTED_WAYPOINTS),
            ),
        )
    ).scalar()
    if found is None:
        request.errors.add(
            'body', 'document_id', 'not a route, a hut nor a climbing site'
        )


@write(
    validators=[body_validator(DismissSchema), validate_document_with_access],
    permission='moderator',
    json=True,
)
def dismiss_missing_access(request):
    """Tell that a document needs no access: it is listed no more."""
    # `POST` `/documents/missing-access/dismiss`
    # {'document_id': @document_id@, 'reason': '...'}
    values = {
        'reason': request.validated.get('reason') or None,
        'dismissed_by': request.authenticated_userid,
        'dismissed_at': func.now(),
    }
    DBSession.execute(
        insert(DismissedMissingAccess)
        .values(document_id=request.validated['document_id'], **values)
        .on_conflict_do_update(index_elements=['document_id'], set_=values)
    )
    return {}


@write(
    validators=[body_validator(RestoreSchema)],
    permission='moderator',
    json=True,
)
def restore_missing_access(request):
    """List again a document told to need no access."""
    # `POST` `/documents/missing-access/restore` {'document_id': @document_id@}
    DBSession.query(DismissedMissingAccess).filter_by(
        document_id=request.validated['document_id']
    ).delete()
    return {}


# their answers, for the OpenAPI document (web.openapi.document_responses)
dismiss_missing_access.response_schema = Empty
restore_missing_access.response_schema = Empty
