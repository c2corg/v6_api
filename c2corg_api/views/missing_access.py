"""The routes and huts without access, listed for the moderators."""

# Read from the database at each request: nothing is stored nor kept up to date
# when a document changes, but the documents a moderator told need no access
# (DismissedMissingAccess).
#
# A route has an access when one of its waypoints is an access, or has one as
# parent or grandparent: the waypoints a route is found by in the search
# (models.association_views). An access of the hut or of the crag is enough.
# A hut has an access when one is linked to it, whichever is the parent.

from geoalchemy2.functions import (
    ST_Y,
    ST_AsGeoJSON,
    ST_Distance,
    ST_Force2D,
    ST_GeometryN,
    ST_StartPoint,
    ST_Transform,
)
from sqlalchemy import and_, exists, func, select, union
from sqlalchemy.dialects.postgresql import insert

from c2corg_api.models import DBSession
from c2corg_api.models.area_association import AreaAssociation
from c2corg_api.models.association import Association
from c2corg_api.models.document import Document, DocumentGeometry
from c2corg_api.models.missing_access import REASON_MAX_LENGTH, DismissedMissingAccess
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE, Route
from c2corg_api.models.waypoint import WAYPOINT_TYPE, Waypoint
from c2corg_api.schemas.base import Schema, body_validator
from c2corg_api.schemas.types import Int, Str
from c2corg_api.views.document_trash import _user, _users
from c2corg_api.views.image_embeds import document_locales, title_fields
from c2corg_api.views.link_suggestions import _titled, _titles
from c2corg_api.views.resource import write
from c2corg_api.web.responses import Empty

LIMIT_DEFAULT = 30
LIMIT_MAX = 100
# the accesses suggested for a document: the nearest ones, within this distance
SUGGESTIONS = 3
SUGGESTIONS_MAX_KM = 20

ROUTES = 'routes'
HUTS = 'huts'

# the tables alone: the mapped classes add the table of the documents
_documents = Document.__table__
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


def _with_children(waypoints, name):
    """Return the waypoints and their children."""
    children = (
        select(Association.child_document_id)
        .join(waypoints, waypoints.c.document_id == Association.parent_document_id)
        .where(Association.child_document_type == WAYPOINT_TYPE)
    )
    return union(select(waypoints.c.document_id), children).cte(name)


def _missing_routes(activity=None):
    """Return the conditions of the routes without access."""
    accesses = _accesses()
    served = _with_children(_with_children(accesses, 'children'), 'grandchildren')
    conditions = [
        _documents.c.type == ROUTE_TYPE,
        # the slacklines have none, most often
        _routes.c.activities != ['slacklining'],
        ~exists().where(
            Association.child_document_id == _documents.c.document_id,
            Association.parent_document_id == served.c.document_id,
        ),
    ]
    if activity is not None:
        conditions.append(_routes.c.activities.contains([activity]))
    return conditions


def _missing_huts():
    """Return the conditions of the huts without access."""
    accesses = _accesses()
    return [
        _waypoints.c.waypoint_type == 'hut',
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


def list_missing_accesses(
    offset, limit, kind=ROUTES, activity=None, area=None, dismissed=False
):
    """Return the routes or huts without access, the most used first."""
    if kind == HUTS:
        table, conditions, used_by = _waypoints, _missing_huts(), ROUTE_TYPE
    else:
        table, conditions, used_by = _routes, _missing_routes(activity), OUTING_TYPE
    conditions.append(_documents.c.redirects_to.is_(None))
    is_dismissed = exists().where(
        DismissedMissingAccess.document_id == _documents.c.document_id
    )
    conditions.append(is_dismissed if dismissed else ~is_dismissed)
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
    source = _documents.join(table, table.c.document_id == _documents.c.document_id)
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
    titles = _titles(ids)
    activities = _activities(ids) if kind == ROUTES else {}
    geometries = _geometries(ids)
    suggestions = _nearest_accesses(ids)
    dismissals = _dismissals(ids) if dismissed else {}
    return {
        'total': total,
        'documents': [
            {
                **_titled(row.document_id, titles),
                'activities': activities.get(row.document_id),
                'uses': row.uses,
                'geometry': geometries.get(row.document_id),
                'suggestions': suggestions.get(row.document_id, []),
                'dismissed': dismissals.get(row.document_id),
            }
            for row in rows
        ],
    }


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


def _nearest_accesses(ids):
    """Return the nearest accesses of each document, the nearest first."""
    # From the start of the track, or the point of the document without one:
    # on the routes that have an access, one of the three nearest is theirs for
    # 94 % of those with a track and 87 % of all (93 % of the huts).
    if not ids:
        return {}
    accesses = _accesses()
    places = (
        select(accesses.c.document_id, DocumentGeometry.geom)
        .join(DocumentGeometry, DocumentGeometry.document_id == accesses.c.document_id)
        .where(DocumentGeometry.geom.isnot(None))
        .cte('places')
        .prefix_with('MATERIALIZED')
    )
    start = ST_StartPoint(ST_GeometryN(ST_Force2D(DocumentGeometry.geom_detail), 1))
    origin = func.coalesce(start, DocumentGeometry.geom)
    origins = (
        select(
            DocumentGeometry.document_id,
            origin.label('geom'),
            # the distances in Web Mercator grow with the latitude
            (func.cos(func.radians(ST_Y(ST_Transform(origin, 4326)))) / 1000).label(
                'km'
            ),
        )
        .where(DocumentGeometry.document_id.in_(ids))
        .cte('origins')
        # computed once, not for each access
        .prefix_with('MATERIALIZED')
    )
    distance = ST_Distance(places.c.geom, origins.c.geom)
    nearest = (
        select(places.c.document_id, (distance * origins.c.km).label('km'))
        .order_by(distance, places.c.document_id)
        .limit(SUGGESTIONS)
        .correlate(origins)
        .lateral('nearest')
    )
    rows = DBSession.execute(
        select(
            origins.c.document_id,
            nearest.c.document_id.label('access_id'),
            nearest.c.km,
        )
        .select_from(origins)
        .join(nearest, nearest.c.km <= SUGGESTIONS_MAX_KM)
        .order_by(origins.c.document_id, nearest.c.km, nearest.c.document_id)
    ).all()
    access_ids = list({row.access_id for row in rows})
    titles = document_locales(access_ids)
    geometries = _geometries(access_ids)
    details = _access_details(access_ids)
    result = {}
    for document_id, access_id, distance in rows:
        elevation, rating = details[access_id]
        result.setdefault(document_id, []).append(
            {
                'document_id': access_id,
                'title': title_fields(titles, access_id)['title'],
                'elevation': elevation,
                'public_transportation_rating': rating,
                'geometry': geometries[access_id],
                'distance_km': round(distance, 2),
            }
        )
    return result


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
    """List the routes or the huts without access."""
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


class DismissSchema(Schema):
    document_id: Int
    reason: Str(max_length=REASON_MAX_LENGTH) = None


class RestoreSchema(Schema):
    document_id: Int


def validate_route_or_hut(request, **kwargs):
    """Check that the document is a route or a hut."""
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
                _waypoints.c.waypoint_type == 'hut',
            ),
        )
    ).scalar()
    if found is None:
        request.errors.add('body', 'document_id', 'not a route nor a hut')


@write(
    validators=[body_validator(DismissSchema), validate_route_or_hut],
    permission='moderator',
    json=True,
)
def dismiss_missing_access(request):
    """Tell that a route or a hut needs no access: it is listed no more."""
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
    """List again a route or a hut told to need no access."""
    # `POST` `/documents/missing-access/restore` {'document_id': @document_id@}
    DBSession.query(DismissedMissingAccess).filter_by(
        document_id=request.validated['document_id']
    ).delete()
    return {}


# their answers, for the OpenAPI document (web.openapi.document_responses)
dismiss_missing_access.response_schema = Empty
restore_missing_access.response_schema = Empty
