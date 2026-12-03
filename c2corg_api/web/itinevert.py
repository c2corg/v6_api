"""The search of the routes reachable by public transport (Itinevert)."""
# The routes call the functions of views/ through web.handlers, as the
# document routes do (#2365). Their parameters are typed (#2512).

from typing import Annotated

from fastapi import Depends, Query, Request

from c2corg_api.httpexceptions import HTTPTooManyRequests
from c2corg_api.security.rate_limiting import navitia_rate_limited
from c2corg_api.views.itinevert import read_check, read_hubs, read_reachable
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.handlers import serve_read, typed_values

User = Annotated[CurrentUser | None, Depends(current_user)]
Lon = Annotated[float, Query(description='The longitude (WGS84).')]
Lat = Annotated[float, Query(description='The latitude (WGS84).')]
Insee = Annotated[
    str | None,
    Query(description='The INSEE code of the town, found from the position else.'),
]
Day = Annotated[str, Query(description='The date, YYYY-MM-DD.')]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint in (
        ('/itinevert/check', check),
        ('/itinevert/hubs', hubs),
        ('/itinevert/reachable', reachable),
    ):
        # typed parameters: described in the OpenAPI document (web.openapi)
        endpoint.described = True
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            tags=['itinevert'],
        )


def _limited(view, bucket):
    """Return the view, refusing the requests of a client over its limit."""

    def limited(request):
        if navitia_rate_limited(request, request.registry.settings, bucket):
            raise HTTPTooManyRequests('Too many public transport searches: retry later')
        return view(request)

    return limited


# the hubs: one or two light Navitia calls; a search: two heavy ones
_read_hubs = _limited(read_hubs, 'navitia')
_read_reachable = _limited(read_reachable, 'navitia_job')
# the check: two light calls
_read_check = _limited(read_check, 'navitia')


def hubs(
    request: Request,
    user: User,
    lon: Lon,
    lat: Lat,
    insee: Insee = None,
    date: Annotated[
        str | None,
        Query(description='A date: whether each hub has its search in cache.'),
    ] = None,
):
    """Return the transport hubs of the town at a position."""
    validated = {'lon': lon, 'lat': lat, 'insee': insee, 'date': date}
    return serve_read(request, user, [typed_values(validated)], _read_hubs)


def reachable(
    request: Request,
    user: User,
    origin: Annotated[
        str, Query(description='The stop area of a hub of /itinevert/hubs.')
    ],
    date: Day,
):
    """Return the waypoints and routes reachable from a hub on a date."""
    validated = {'origin': origin, 'date': date}
    return serve_read(request, user, [typed_values(validated)], _read_reachable)


def check(
    request: Request,
    user: User,
    origin: Annotated[
        str, Query(description='The stop area of a hub of /itinevert/hubs.')
    ],
    date: Day,
    waypoint: Annotated[
        int, Query(description='The access waypoint the route is reached from.')
    ],
    return_waypoint: Annotated[
        int | None,
        Query(description='The access waypoint the return leaves from.'),
    ] = None,
):
    """Return the real arrival and departure at the access of a route."""
    validated = {
        'origin': origin,
        'date': date,
        'waypoint': waypoint,
        'return_waypoint': return_waypoint,
    }
    return serve_read(request, user, [typed_values(validated)], _read_check)
