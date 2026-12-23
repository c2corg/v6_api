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
    departure: int
    arrival_waypoint_id: int
    departure_waypoint_id: int
    time_on_site: int = Field(description='In minutes.')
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
    routes: list[ReachableRoute] = Field(description='The longest time on site first.')


class CheckedJourney(Inline):
    arrival: int
    departure: int
    transfers: int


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
