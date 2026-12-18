"""The answers of the stop areas of public transports (web.stopareas)."""

from pydantic import Field, RootModel

from c2corg_api.web.responses import Inline, ResponseModel


class StopareaCoordinates(Inline):
    x: float
    y: float


class Stoparea(ResponseModel):
    """A stop area of public transports, as Navitia names it."""

    id: int = Field(description='The stop area id.')
    navitia_id: str = Field(description='The id of the stop area in Navitia.')
    stoparea_name: str
    line: str
    operator: str
    coordinates: StopareaCoordinates | None = Field(
        description='The point, in EPSG:3857; `null` without geometry.'
    )


class Stopareas(ResponseModel):
    documents: list[Stoparea] = Field(description='The stop areas of the page.')
    total_results: int = Field(description='All the stop areas.')


class StopareaAttributes(Inline):
    navitia_id: str
    stoparea_name: str
    line: str
    operator: str
    geom: str | None = Field(
        description='The point, in EPSG:3857, as hex-encoded (E)WKB; `null` '
        'without geometry.'
    )


class StopareaInfo(ResponseModel):
    """The attributes of a stop area."""

    stoparea_id: int
    attributes: StopareaAttributes


class WaypointStoparea(Stoparea):
    """A stop area near a waypoint."""

    distance: float = Field(
        description='The distance from the waypoint, rounded to 2 decimals.'
    )


class WaypointStopareas(ResponseModel):
    """The stop areas near a waypoint (none for an unknown waypoint)."""

    waypoint_id: int
    stopareas: list[WaypointStoparea]


class WaypointReachability(RootModel[bool]):
    """Whether the waypoint has a stop area near it (`false` if unknown)."""


class WaypointStopareaAttributes(Inline):
    stoparea_id: int
    waypoint_id: int
    distance: float = Field(description='The distance from the waypoint.')


class WaypointStopareaInfo(ResponseModel):
    """The link between a waypoint and a stop area near it."""

    waypoint_stoparea_id: int
    attributes: WaypointStopareaAttributes
