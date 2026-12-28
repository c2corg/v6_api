"""The answers of the search of the routes reachable by public transport."""

from pydantic import Field

from c2corg_api.web.responses import Inline, JsonObject, ResponseModel


class ExitGate(Inline):
    id: str = Field(description='The Navitia stop area: the origin of a search.')
    name: str
    lon: float
    lat: float
    lines: int = Field(description='The distinct lines leaving from the gate.')
    modes: JsonObject = Field(
        description='The number of lines per physical mode (`Train`, `Coach`...).'
    )
    distance: int = Field(
        None, description='The distance to the position asked, in meters.'
    )
    cached: bool = Field(
        None,
        description='Whether the search of the date is already computed: an '
        'immediate answer. Only with a date.',
    )
    page: int = Field(
        None,
        description='The page of the town (a collaborative article of soft '
        'mobility) whose access waypoint chose this hub. Only for a hub chosen '
        'by the members.',
    )


class ItinevertHubs(ResponseModel):
    """The exit gates of the zone, the best for the position first."""

    insee: str | None = Field(description='The INSEE code of the zone.')
    hubs: list[ExitGate]
    day_class: str = Field(
        None, description='The class of days of the date asked. Only with a date.'
    )


class ReachableWaypoint(Inline):
    id: int
    arrival: int | None = Field(
        description='The earliest arrival, in minutes from the midnight.'
    )
    departure: int | None = Field(
        description='The latest departure, in minutes from the midnight.'
    )


class ReachableRoute(Inline):
    id: int
    arrival: int
    departure: int | None = Field(description='Null for a one-way trip.')
    arrival_waypoint_id: int
    departure_waypoint_id: int | None = Field(description='Null for a one-way trip.')
    time_on_site: int | None = Field(description='In minutes; null for a one-way trip.')
    duration: int | None = Field(description='In minutes; null when unknown.')


class ItinevertReachable(ResponseModel):
    """The waypoints and routes reachable from a gate on a date."""

    origin: str
    origin_name: str | None = Field(
        description='Null for a gate registered before its name was.'
    )
    origin_lon: float
    origin_lat: float
    origin_insee: str
    date: str = Field(description='YYYY-MM-DD.')
    day_class: str
    computed_on: str = Field(description='The date the class of days was computed on.')
    waypoints: list[ReachableWaypoint]
    routes: list[ReachableRoute] = Field(
        description='The longest time on site first; the earliest arrival first '
        'for a one-way trip.'
    )


class CheckedSection(Inline):
    type: str | None = Field(
        description='Of Navitia: `public_transport`, `street_network`, '
        '`transfer`, `crow_fly`...'
    )
    mode: str | None = Field(description='The mode of a walk (`walking`...).')
    departure: int = Field(description='In minutes from the midnight.')
    arrival: int = Field(description='In minutes from the midnight.')
    from_name: str | None
    to_name: str | None
    line: str | None = Field(description='The code of the line.')
    commercial_mode: str | None = Field(description='`TER`, `Bus`, `Car`...')
    physical_mode: str | None
    network: str | None
    direction: str | None
    color: str | None = Field(description='Of the line, hexadecimal without #.')
    text_color: str | None
    coordinates: list[list[float]] = Field(
        description='The path, [lon, lat] (WGS84); from stop to stop for a '
        'line without shape.'
    )


class CheckedJourney(Inline):
    arrival: int
    departure: int
    transfers: int
    sections: list[CheckedSection] = Field(
        description='The journey from the address to the stop of the access, '
        'or back: the walk to the waypoint is in the times of the check.'
    )


class ItinevertCheck(ResponseModel):
    """The real times of a route from the address, with the timetables of the date."""

    lon: float
    lat: float
    date: str = Field(description='YYYY-MM-DD.')
    waypoint: int
    return_waypoint: int
    arrival: int | None = Field(
        description='At the access, in minutes from the midnight; null when '
        'Navitia finds nothing.'
    )
    departure: int | None = Field(
        description='Of the return, in minutes from the midnight; null when '
        'Navitia finds nothing.'
    )
    time_on_site: int | None = Field(description='In minutes.')
    outbound: CheckedJourney | None
    return_: CheckedJourney | None = Field(alias='return')
    one_way: bool = Field(description='The outbound alone was checked.')
