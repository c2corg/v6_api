"""The timetables of the public transport map (web/transport.py)."""

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel


class TransportWaypoint(Inline):
    document_id: int
    title: str | None
    distance: float = Field(description='The walk to the stop, in km.')


class TransportRoute(Inline):
    document_id: int
    title: str | None


class TransportOuting(Inline):
    document_id: int
    title: str | None
    date_end: str = Field(description='YYYY-MM-DD.')


class TransportAssociations(Inline):
    """The documents near the stops."""

    waypoints: list[TransportWaypoint] = Field(description='The nearest ones.')
    waypoint_ids: list[int] = Field(
        description='All of them, nearest first: to filter the lists of routes '
        'and outings.'
    )
    routes: list[TransportRoute]
    outings: list[TransportOuting]


class TransportStopArea(Inline):
    id: str = Field(description='The Navitia id.')
    name: str | None
    lon: float
    lat: float


class TransportDepartures(Inline):
    line_id: str | None
    route_id: str | None
    code: str | None
    name: str | None
    color: str | None = Field(description='RRGGBB, as Navitia gives it.')
    text_color: str | None
    network: str | None
    mode: str | None
    direction: str | None
    departures: list[str] = Field(description='The times of the day (HH:MM).')
    on_demand: list[str] = Field(description='The departures to book beforehand.')


class TransportLine(Inline):
    """The line of Navitia, to tell whose timetable it is."""

    line_id: str = Field(description='The Navitia id.')
    code: str | None
    name: str | None
    network: str | None
    mode: str | None


class TransportLineStop(Inline):
    id: str | None
    name: str | None
    stop_area_id: str | None


class TransportTrip(Inline):
    times: list[str | None] = Field(
        description='The time at each stop (HH:MM), null where it does not call. '
        'A trip belongs to the day it starts: its last times may be after midnight.'
    )
    on_demand: bool


class TransportDirection(Inline):
    direction: str | None
    stops: list[TransportLineStop]
    trips: list[TransportTrip]


PUBLISHED = Field(
    description='False when Navitia has no timetable for that day yet: nothing '
    'is known, which is not a day without service.'
)
NEXT_DATE = Field(
    description='The next day of service (YYYY-MM-DD) when nothing runs that '
    'day, only with `search_next`; null without any within 30 days.'
)


class TransportStopSchedules(ResponseModel):
    """The planned departures of a stop on a day."""

    stop_area: TransportStopArea
    date: str
    lines: list[TransportDepartures]
    published: bool = PUBLISHED
    next_date: str | None = NEXT_DATE
    associations: TransportAssociations


class TransportLineSchedules(ResponseModel):
    """The planned timetable of a line on a day."""

    line: TransportLine
    date: str
    directions: list[TransportDirection]
    stop_area_ids: list[str] = Field(description='The stops of all the directions.')
    published: bool = PUBLISHED
    next_date: str | None = NEXT_DATE
    associations: TransportAssociations
