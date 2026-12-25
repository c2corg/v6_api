"""The answer of the list of the documents without access (views.missing_access)."""

import datetime

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel
from c2corg_api.web.responses.link_suggestions import SuggestedDocument
from c2corg_api.web.responses.moderation import UserSummary


class PointGeometry(Inline):
    geom: str = Field(description='The point, in GeoJSON (EPSG:3857).')


class SuggestedAccess(Inline):
    """An access near a document without one."""

    document_id: int
    title: str | None
    elevation: int | None
    public_transportation_rating: str | None
    geometry: PointGeometry
    distance_km: float = Field(
        description='From the start of the track of the document, or from its '
        'point without one.'
    )


class MissingAccessDismissal(Inline):
    """Who told that a document needs no access, when and why."""

    reason: str | None
    by: UserSummary | None
    at: datetime.datetime


class DocumentWithoutAccess(SuggestedDocument):
    activities: list[str] | None = Field(
        description='The activities of a route, null for a hut.'
    )
    uses: int = Field(description='The outings of the route, the routes of the hut.')
    geometry: PointGeometry | None
    suggestions: list[SuggestedAccess] = Field(
        description='The nearest accesses, three at most, within 20 km.'
    )
    dismissed: MissingAccessDismissal | None = Field(
        description='null: not told to need no access.'
    )


class MissingAccesses(ResponseModel):
    """The routes or the huts without access, the most used first."""

    total: int
    documents: list[DocumentWithoutAccess]
