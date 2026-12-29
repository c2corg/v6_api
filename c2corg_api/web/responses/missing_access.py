"""The answers about the documents without access (views.missing_access)."""

import datetime

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel
from c2corg_api.web.responses.link_suggestions import SuggestedDocument
from c2corg_api.web.responses.moderation import UserSummary


class PointGeometry(Inline):
    geom: str = Field(description='The point, in GeoJSON (EPSG:3857).')


class WaypointOfAccess(Inline):
    """The waypoint of a route that has an access."""

    document_id: int
    title: str | None
    waypoint_type: str


class SuggestedAccess(Inline):
    """An access suggested for a document without one."""

    document_id: int
    title: str | None
    elevation: int | None
    public_transportation_rating: str | None
    geometry: PointGeometry
    distance_km: float | None = Field(
        description='From the start of the track of the document, or from its '
        'point without one. null: the document has neither.'
    )
    access_of: WaypointOfAccess | None = Field(
        description='The waypoint of the route this access is linked to, its hut '
        'for example. null: suggested for its distance only.'
    )
    outings: int = Field(
        description='The outings of this route only, among the last ten with a '
        'track, whose track starts or ends within 1 km of this access. One counts '
        'for each access it is near. 0 for a waypoint.'
    )
    outings_with_track: int = Field(
        description='How many outings `outings` is counted among: those of this '
        'route only with a track, ten at most. The same for all the accesses of the '
        'document, 0 when none is near a track.'
    )


class OutingWithoutAccess(Inline):
    """An outing whose track is not near any access."""

    document_id: int
    title: str | None
    date_start: datetime.date
    date_end: datetime.date


class MissingAccessDismissal(Inline):
    """Who told that a document needs no access, when and why."""

    reason: str | None
    by: UserSummary | None
    at: datetime.datetime


class DocumentWithoutAccess(SuggestedDocument):
    activities: list[str] | None = Field(
        description='The activities of a route, null for a waypoint.'
    )
    uses: int = Field(
        description='The outings of the route, the routes of the waypoint.'
    )
    geometry: PointGeometry | None
    suggestions: list[SuggestedAccess] = Field(
        description='The accesses the tracks of its outings are near, the most '
        'outings first, then those of the waypoints of the route (three at most), '
        'then the others of the six nearest ones, within 20 km.'
    )
    outings_without_access: list[OutingWithoutAccess] = Field(
        description='The last outings with a track (three at most), when none is '
        'near an access: one may have to be created. Empty otherwise, and for a '
        'waypoint.'
    )
    dismissed: MissingAccessDismissal | None = Field(
        description='null: not told to need no access.'
    )


class RangeWithoutAccess(Inline):
    """A range and its documents without access."""

    document_id: int
    title: str | None
    documents: int


class MissingAccesses(ResponseModel):
    """The routes, huts or climbing sites without access, the most used first."""

    total: int
    ranges: list[RangeWithoutAccess] | None = Field(
        None,
        description='On the first page: the ranges of these documents (the '
        'filters but the area), the most first, for the area filter.',
    )
    documents: list[DocumentWithoutAccess]


class AccessSuggestions(ResponseModel):
    """The accesses suggested for a document being edited."""

    accesses: list[SuggestedAccess] = Field(
        description='Those the tracks of the outings of the route given are near, the '
        'most outings first, then those of the waypoints given (three at most), '
        'then the others of the six nearest ones, within 20 km.'
    )
    dismissed: bool = Field(
        description='Whether a moderator told that the route given needs no access: '
        'none is to be asked for.'
    )
