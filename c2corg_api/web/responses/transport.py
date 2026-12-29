"""The timetables of the public transport map (web/transport.py)."""

from pydantic import Field

from c2corg_api.web.responses import Inline, ResponseModel


class TransportWaypoint(Inline):
    document_id: int
    title: str | None
    waypoint_type: str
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


DAYS = Field(description='The days it runs: 1 for Monday, 7 for Sunday.')
FIRST_DAY = Field(
    description='The timetable is the one of seven days (YYYY-MM-DD): from Monday, '
    'or from today at the earliest.'
)
LAST_DAY = Field(
    description='Less than seven days for a line with too many departures: the '
    'last day known whole.'
)


class TransportDeparture(Inline):
    time: str = Field(description='HH:MM.')
    days: list[int] = DAYS
    on_demand: bool = Field(description='To book beforehand.')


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
    departures: list[TransportDeparture]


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
    label: str | None = Field(description='The name, then the town in brackets.')
    stop_area_id: str | None


class TransportTrip(Inline):
    times: list[str | None] = Field(
        description='The time at each stop (HH:MM), null where it does not call. '
        'A trip belongs to the day it starts: its last times may be after midnight.'
    )
    days: list[int] = DAYS
    on_demand: bool


class TransportDirection(Inline):
    direction: str | None
    stops: list[TransportLineStop]
    trips: list[TransportTrip]


PUBLISHED = Field(
    description='False when Navitia has no timetable for that week yet: nothing '
    'is known, which is not a week without service.'
)
NEXT_DATE = Field(
    description='The next day of service (YYYY-MM-DD) when nothing runs that '
    'week, only with `search_next`; null without any within 30 days.'
)


class TransportStopSchedules(ResponseModel):
    """The planned departures of a stop in a week."""

    stop_area: TransportStopArea
    first_day: str = FIRST_DAY
    last_day: str = LAST_DAY
    lines: list[TransportDepartures]
    published: bool = PUBLISHED
    next_date: str | None = NEXT_DATE
    associations: TransportAssociations


class TransportLineSchedules(ResponseModel):
    """The planned timetable of a line in a week."""

    line: TransportLine
    first_day: str = FIRST_DAY
    last_day: str = LAST_DAY
    directions: list[TransportDirection]
    stop_area_ids: list[str] = Field(description='The stops of all the directions.')
    published: bool = PUBLISHED
    next_date: str | None = NEXT_DATE
    associations: TransportAssociations
