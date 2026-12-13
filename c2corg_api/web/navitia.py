"""The Navitia routes: journeys, isochrones, and the jobs of the journey searches."""
# The routes call the functions of views/ through web.handlers, as the
# document routes do (#2365). Their parameters are
# declared (#2512): the required ones are checked for their presence only, as
# their validators did, and the views read them all in the query string.

from functools import wraps
from inspect import Parameter, Signature
from typing import Annotated

from fastapi import Depends, Path, Query, Request

from c2corg_api.security.rate_limiting import (
    navitia_rate_limited,
    rate_limited,
    too_many_requests,
)
from c2corg_api.views.navitia import (
    read_isochrone_reachable_routes,
    read_isochrone_reachable_waypoints,
    read_journey_reachable_routes_progress,
    read_journey_reachable_routes_result,
    read_journey_reachable_waypoints_progress,
    read_journey_reachable_waypoints_result,
    read_journeys,
    start_journey_reachable_routes,
    start_journey_reachable_waypoints,
)
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.auth import CurrentUser, current_user
from c2corg_api.web.handlers import serve_read
from c2corg_api.web.responses import RawAnswer
from c2corg_api.web.responses.navitia import (
    JOB_PROGRESS,
    IsochroneDocuments,
    NavitiaJob,
    NavitiaJobResult,
    NavitiaJourneys,
)

User = Annotated[CurrentUser | None, Depends(current_user)]

JOURNEY = ['from', 'to', 'datetime', 'datetime_represents']
JOURNEY_OPTIONAL = [
    'max_duration_to_pt',
    'walking_speed',
    'bike_speed',
    'bss_speed',
    'car_speed',
    'forbidden_uris',
    'allowed_id',
    'first_section_mode',
    'last_section_mode',
    'max_walking_duration_to_pt',
    'max_nb_transfers',
    'min_nb_journeys',
    'max_bike_duration_to_pt',
    'max_bss_duration_to_pt',
    'max_car_duration_to_pt',
    'timeframe_duration',
    'max_walking_direct_path_duration',
    'wheelchair',
    'traveler_type',
    'data_freshness',
]
ISOCHRONE = ['from', 'datetime', 'datetime_represents', 'boundary_duration']
JOURNEY_REACHABLE = [
    'from',
    'datetime',
    'datetime_represents',
    'walking_speed',
    'max_walking_duration_to_pt',
]

# (path, function, required parameters, optional parameters[, rate limit
# bucket]): the routes calling Navitia are limited per client
# (security.rate_limiting.NAVITIA_RATE_LIMITS, BUCKETS). Their summaries are
# in SUMMARIES.
ROUTES = [
    ('/navitia/journeys', read_journeys, JOURNEY, JOURNEY_OPTIONAL, 'navitia'),
    (
        '/navitia/isochronesreachableroutes',
        read_isochrone_reachable_routes,
        ISOCHRONE,
        [],
        'navitia',
    ),
    (
        '/navitia/isochronesreachablewaypoints',
        read_isochrone_reachable_waypoints,
        ISOCHRONE,
        [],
        'navitia',
    ),
    (
        '/navitia/journeyreachableroutes/start',
        start_journey_reachable_routes,
        JOURNEY_REACHABLE,
        [],
        'navitia_job',
    ),
    (
        '/navitia/journeyreachablewaypoints/start',
        start_journey_reachable_waypoints,
        JOURNEY_REACHABLE,
        [],
        'navitia_job',
    ),
    (
        '/navitia/journeyreachableroutes/result/{job_id}',
        read_journey_reachable_routes_result,
        [],
        [],
    ),
    (
        '/navitia/journeyreachablewaypoints/result/{job_id}',
        read_journey_reachable_waypoints_result,
        [],
        [],
    ),
    # the progress is a stream of server-sent events, until the job ends
    (
        '/navitia/journeyreachableroutes/progress/{job_id}',
        read_journey_reachable_routes_progress,
        [],
        [],
    ),
    (
        '/navitia/journeyreachablewaypoints/progress/{job_id}',
        read_journey_reachable_waypoints_progress,
        [],
        [],
    ),
]

# the summaries of the routes, for the OpenAPI document
SUMMARIES = {
    read_journeys: 'Search the public transport journeys between two places',
    read_isochrone_reachable_routes: 'List the routes reachable within a travel time',
    read_isochrone_reachable_waypoints: (
        'List the waypoints reachable within a travel time'
    ),
    start_journey_reachable_routes: (
        'Start a search of the routes reachable by a journey'
    ),
    start_journey_reachable_waypoints: (
        'Start a search of the waypoints reachable by a journey'
    ),
    read_journey_reachable_routes_result: 'Get the routes found by a search',
    read_journey_reachable_waypoints_result: 'Get the waypoints found by a search',
    read_journey_reachable_routes_progress: (
        'Follow the progress of a search of reachable routes'
    ),
    read_journey_reachable_waypoints_progress: (
        'Follow the progress of a search of reachable waypoints'
    ),
}

# the answers, for the OpenAPI document (web.responses); the progress is a
# stream of server-sent events (a RawAnswer)
RESPONSES = {
    read_journeys: NavitiaJourneys,
    read_isochrone_reachable_routes: IsochroneDocuments,
    read_isochrone_reachable_waypoints: IsochroneDocuments,
    start_journey_reachable_routes: NavitiaJob,
    start_journey_reachable_waypoints: NavitiaJob,
    read_journey_reachable_routes_result: NavitiaJobResult,
    read_journey_reachable_waypoints_result: NavitiaJobResult,
    read_journey_reachable_routes_progress: JOB_PROGRESS,
    read_journey_reachable_waypoints_progress: JOB_PROGRESS,
}


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, function, required, optional, *bucket in ROUTES:
        app.add_api_route(
            path,
            _endpoint(
                _limited(function, *bucket) if bucket else function,
                required,
                optional,
                '{job_id}' in path,
                RESPONSES.get(function),
            ),
            methods=['GET', 'HEAD'],
            operation_id=function.__name__,
            summary=SUMMARIES[function],
            tags=[tags.PUBLIC_TRANSPORT],
        )


def _limited(function, bucket):
    """Return the view, refusing the requests of a client over its limit."""

    @rate_limited(bucket)
    @wraps(function)
    def view(request):
        retry_after = navitia_rate_limited(request, request.registry.settings, bucket)
        if retry_after:
            raise too_many_requests(
                retry_after, 'Too many public transport searches: retry later'
            )
        return function(request)

    return view


def _endpoint(function, required, optional, job, response_schema):
    def endpoint(request: Request, user: User, **parameters):
        return serve_read(request, user, [], function)

    endpoint.__name__ = function.__name__
    endpoint.__signature__ = Signature(
        [
            Parameter('request', Parameter.POSITIONAL_OR_KEYWORD, annotation=Request),
            Parameter('user', Parameter.POSITIONAL_OR_KEYWORD, annotation=User),
            *_parameters(required, optional, job),
        ]
    )
    # described in the OpenAPI document (see web.openapi), with the 429 of
    # its rate limit and the 503 of the daily budget of Navitia
    endpoint.described = True
    endpoint.rate_limits = getattr(function, 'rate_limits', ())
    endpoint.navitia_budget = getattr(function, 'navitia_budget', False)
    if isinstance(response_schema, RawAnswer):
        endpoint.raw_answer = response_schema
    elif response_schema is not None:
        endpoint.response_schema = response_schema
    return endpoint


def _parameters(required, optional, job):
    # `from` is a Python keyword: the parameters are named by their alias
    if job:
        yield Parameter(
            'job_id',
            Parameter.KEYWORD_ONLY,
            annotation=Annotated[str, Path(description='The id of the job.')],
        )
    for name in required:
        query = Query(alias=name, description='Required, passed to Navitia.')
        yield Parameter(
            f'p_{name}', Parameter.KEYWORD_ONLY, annotation=Annotated[str, query]
        )
    for name in optional:
        query = Query(alias=name, description='Passed to Navitia.')
        yield Parameter(
            f'p_{name}',
            Parameter.KEYWORD_ONLY,
            annotation=Annotated[str | None, query],
            default=None,
        )
