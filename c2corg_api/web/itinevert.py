"""The search of the routes reachable by public transport (Itinevert)."""
# The routes call the functions of views/ through web.handlers, as the
# document routes do (#2365). Their parameters are typed (#2512).

from functools import wraps
from typing import Annotated

from fastapi import Depends, Query, Request

from c2corg_api.security.rate_limiting import (
    navitia_rate_limited,
    rate_limited,
    too_many_requests,
)
from c2corg_api.views.itinevert import read_check, read_hubs, read_reachable
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.handlers import serve_read, typed_values
from c2corg_api.web.responses.itinevert import (
    ItinevertCheck,
    ItinevertHubs,
    ItinevertReachable,
)

User = Annotated[CurrentUser | None, Depends(current_user)]
Lon = Annotated[float, Query(description='The longitude (WGS84).')]
Lat = Annotated[float, Query(description='The latitude (WGS84).')]
Insee = Annotated[
    str | None,
    Query(description='The INSEE code of the town, found from the position else.'),
]
Day = Annotated[str, Query(description='The date, YYYY-MM-DD.')]
OneWay = Annotated[
    bool,
    Query(description='A one-way trip: the return another day, or from elsewhere.'),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint, summary in (
        ('/itinevert/check', check, 'Check a route from an address on a date'),
        ('/itinevert/hubs', hubs, 'List the exit gates of a zone'),
        (
            '/itinevert/reachable',
            reachable,
            'List the routes reachable from an exit gate',
        ),
    ):
        # typed parameters: described in the OpenAPI document (web.openapi)
        endpoint.described = True
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tags.PUBLIC_TRANSPORT],
        )


def _limited(view, bucket):
    """Return the view, refusing the requests of a client over its limit."""

    @rate_limited(bucket)
    @wraps(view)
    def limited(request):
        retry_after = navitia_rate_limited(request, request.registry.settings, bucket)
        if retry_after:
            raise too_many_requests(
                retry_after, 'Too many public transport searches: retry later'
            )
        return view(request)

    return limited


# the hubs: one or two light Navitia calls; a search: two heavy ones
_read_hubs = _limited(read_hubs, 'navitia')
_read_reachable = _limited(read_reachable, 'navitia_job')
# the check: two light calls, one for a one-way trip
_read_check = _limited(read_check, 'navitia')


def hubs(
    request: Request,
    user: User,
    lon: Annotated[
        float | None, Query(description='The longitude (WGS84), without a page.')
    ] = None,
    lat: Annotated[
        float | None, Query(description='The latitude (WGS84), without a page.')
    ] = None,
    page: Annotated[
        int | None,
        Query(
            description='A page of a town (an article of the category soft '
            'mobility) instead of a position: the hubs are its access waypoints.'
        ),
    ] = None,
    insee: Insee = None,
    date: Annotated[
        str | None,
        Query(description='A date: whether each hub has its search in cache.'),
    ] = None,
):
    """Return the transport hubs of the town at a position."""
    validated = {'lon': lon, 'lat': lat, 'page': page, 'insee': insee, 'date': date}
    return serve_read(request, user, [typed_values(validated)], _read_hubs)


def reachable(
    request: Request,
    user: User,
    origin: Annotated[
        str, Query(description='The stop area of a hub of /itinevert/hubs.')
    ],
    date: Day,
    one_way: OneWay = False,
):
    """Return the waypoints and routes reachable from a hub on a date."""
    validated = {'origin': origin, 'date': date, 'one_way': one_way}
    return serve_read(request, user, [typed_values(validated)], _read_reachable)


def check(
    request: Request,
    user: User,
    lon: Lon,
    lat: Lat,
    date: Day,
    waypoint: Annotated[
        int, Query(description='The access waypoint the route is reached from.')
    ],
    return_waypoint: Annotated[
        int | None,
        Query(description='The access waypoint the return leaves from.'),
    ] = None,
    one_way: OneWay = False,
):
    """Return the real arrival and departure at the access of a route."""
    validated = {
        'lon': lon,
        'lat': lat,
        'date': date,
        'waypoint': waypoint,
        'return_waypoint': return_waypoint,
        'one_way': one_way,
    }
    return serve_read(request, user, [typed_values(validated)], _read_check)


hubs.response_schema = ItinevertHubs
reachable.response_schema = ItinevertReachable
check.response_schema = ItinevertCheck
# the 429 of the limits, declared in the OpenAPI document (web.openapi)
hubs.rate_limits = _read_hubs.rate_limits
reachable.rate_limits = _read_reachable.rate_limits
check.rate_limits = _read_check.rate_limits
