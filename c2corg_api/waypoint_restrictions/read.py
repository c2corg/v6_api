"""The restrictions of a waypoint, as the waypoint views answer them (#2806)."""

from sqlalchemy import select

from c2corg_api.models import DBSession
from c2corg_api.models.waypoint_restriction import WaypointRestriction
from c2corg_api.views import serialize
from c2corg_api.waypoint_restrictions.ffvl import PARAGLIDING_TYPES

FIELDS = (
    'source',
    'source_ref',
    'status',
    'restrictions',
    'warnings',
    'alert',
    'source_updated_at',
    'fetched_at',
)


def set_restrictions(waypoint):
    """Set the harvested restrictions of a take-off or landing (read-only).

    `restrictions`: a list (empty without any), only on the waypoint types a
    source covers. The cache version of the waypoint moves with them.
    """
    if waypoint.waypoint_type not in PARAGLIDING_TYPES:
        return
    rows = DBSession.scalars(
        select(WaypointRestriction)
        .where(WaypointRestriction.waypoint_id == waypoint.document_id)
        .order_by(WaypointRestriction.source)
    ).all()
    waypoint.restrictions = [
        serialize({field: getattr(row, field) for field in FIELDS}) for row in rows
    ]
