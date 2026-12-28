"""The outings of the partner sites, merged with those of c2c."""
# The parameters are read as strings and checked together by
# views.partner_outings (the date window and the rating interval are checked
# as a whole): an invalid one is a 400 `invalid <name>` in the error envelope.

from typing import Annotated

from fastapi import Path, Query, Response

from c2corg_api.httpexceptions import HTTPNotFound
from c2corg_api.views.partner_common import (
    DEFAULT_DAYS,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MAX_SPAN_DAYS,
    MAX_SPAN_DAYS_WAYPOINT,
    InvalidParam,
)
from c2corg_api.views.partner_outings import (
    TRACK_CACHE_SECONDS,
    list_partner_outings,
    list_sources,
    parse_params,
    read_track,
)
from c2corg_api.views.partner_routes import list_partner_routes
from c2corg_api.views.partner_routes import parse_params as parse_route_params
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.responses.partner_outings import (
    PartnerOutings,
    PartnerRoutes,
    PartnerSources,
    PartnerTrack,
)

CACHE_CONTROL = 'public, max-age=120'

Text = str | None


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint, summary in (
        (
            '/partner-outings',
            partner_outings,
            'List the outings of the partner sites and of c2c',
        ),
        (
            '/partner-outings/sources',
            partner_outings_sources,
            'Get the health of the partner sources',
        ),
        (
            '/partner-outings/{id}/track',
            partner_outing_track,
            'Get the track of a partner outing',
        ),
        (
            '/partner-routes',
            partner_routes,
            'List the partner routes of a waypoint or a route',
        ),
    ):
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tags.PARTNER_SITES],
        )


def partner_outings(
    response: Response,
    a: Annotated[Text, Query(description='Area ids, comma separated.')] = None,
    bbox: Annotated[
        Text, Query(description='`xmin,ymin,xmax,ymax` in EPSG:3857.')
    ] = None,
    region: Annotated[
        Text,
        Query(
            description='An avalanche region valid today (`FR-14`, see '
            '`/avalanche/regions`): the outings located in its polygon.'
        ),
    ] = None,
    date: Annotated[
        Text,
        Query(
            description='`YYYY-MM-DD` or `start,end` (at most '
            f'{MAX_SPAN_DAYS} days apart, {MAX_SPAN_DAYS_WAYPOINT} with `w`, '
            f'`for_route` or `for_waypoint` of an existing document): the last '
            f'{DEFAULT_DAYS} days by default, with those too.'
        ),
    ] = None,
    act: Annotated[Text, Query(description='Activities, comma separated.')] = None,
    trat: Annotated[
        Text,
        Query(description='Ski rating interval `min,max` (`3.1,4.3`, `,3.3`, `4.1,`).'),
    ] = None,
    steep: Annotated[
        Text, Query(description='`true`/`1` or `false`/`0`: steep skiing or not.')
    ] = None,
    sources: Annotated[
        Text,
        Query(description='Sources, comma separated, `c2c` included: all by default.'),
    ] = None,
    w: Annotated[
        Text,
        Query(
            description='A c2c waypoint id: the outings of its routes (c2c), and '
            'the partner outings that go through it (`waypoints`, any role). '
            f'Lifts the span of `date` to {MAX_SPAN_DAYS_WAYPOINT} days (the '
            f'default window stays {DEFAULT_DAYS} days).'
        ),
    ] = None,
    for_route: Annotated[
        Text,
        Query(
            description='A c2c route id: labels every item with its `relation` to '
            'the route and adds its partner outings wherever they are, first. Not '
            'with `for_waypoint`; an unknown route answers as without. Lifts the '
            f'span of `date` to {MAX_SPAN_DAYS_WAYPOINT} days.'
        ),
    ] = None,
    for_waypoint: Annotated[
        Text,
        Query(
            description='A c2c waypoint id: as `for_route`, for a waypoint (the '
            'relations are `summit` and `nearby`).'
        ),
    ] = None,
    pl: Annotated[
        Text,
        Query(
            description='The language of the titles of c2c and of the areas, and of '
            'the title of `match`.'
        ),
    ] = None,
    limit: Annotated[
        Text, Query(description=f'1 to {MAX_LIMIT}: {DEFAULT_LIMIT} by default.')
    ] = None,
    offset: Annotated[Text, Query(description='The first result, from 0.')] = None,
):
    """Return the outings of the partner sites and of c2c, newest first.

    With `for_route` or `for_waypoint`: see `relation` and `match` of the items.

    The answer is cached twice, in Redis (120 s) and by the clients
    (`Cache-Control: max-age=120`): a new harvest can take up to about 4
    minutes to show.
    """
    raw = {
        'a': a,
        'bbox': bbox,
        'region': region,
        'date': date,
        'act': act,
        'trat': trat,
        'steep': steep,
        'sources': sources,
        'w': w,
        'for_route': for_route,
        'for_waypoint': for_waypoint,
        'pl': pl,
        'limit': limit,
        'offset': offset,
    }
    try:
        params = parse_params(raw)
    except InvalidParam as e:
        return _invalid(e.name, e.description)
    try:
        with request_session() as session:
            answer = list_partner_outings(session, params)
    except InvalidParam as e:
        # an unknown `region`, or the span of `date` of a reference that is
        # unknown (see `_list`)
        return _invalid(e.name, e.description)
    response.headers['Cache-Control'] = CACHE_CONTROL
    return answer


def partner_routes(
    response: Response,
    w: Annotated[
        Text,
        Query(
            description='A c2c waypoint id: the partner routes of the outings '
            'linked to it (any role; a merged waypoint answers as the one it was '
            'merged into). `w` or `r` is required, not both.'
        ),
    ] = None,
    r: Annotated[
        Text,
        Query(
            description='A c2c route id: the partner routes that are this route '
            '(by title, see `match`), found among the outings linked to its '
            'waypoints (main and associated). `w` or `r` is required, not both.'
        ),
    ] = None,
    all_: Annotated[
        Text,
        Query(
            alias='all',
            description='`true`/`1`, with `r` only: every partner route of the '
            'waypoints of the route with its `match` (which can be another c2c '
            'route), not only the ones that are the route.',
        ),
    ] = None,
    act: Annotated[
        Text, Query(description='Activities of the outings, comma separated.')
    ] = None,
    sources: Annotated[
        Text,
        Query(description='Partner sources, comma separated: all by default.'),
    ] = None,
    date: Annotated[
        Text,
        Query(
            description='`YYYY-MM-DD` or `start,end` (at most '
            f'{MAX_SPAN_DAYS_WAYPOINT} days apart): the outings of that range '
            'only. Without it every stored outing counts.'
        ),
    ] = None,
    pl: Annotated[
        Text,
        Query(description='The language of the titles of the c2c documents.'),
    ] = None,
    limit: Annotated[
        Text, Query(description=f'1 to {MAX_LIMIT}: {DEFAULT_LIMIT} by default.')
    ] = None,
    offset: Annotated[Text, Query(description='The first result, from 0.')] = None,
):
    """Return the partner routes of a c2c waypoint or route, the latest first.

    A partner route is a topo of skitour.fr or bivouak.net, an itinerary of
    gulliver.it, a route of gipfelbuch.ch: it is derived from the partner outings
    that name it and are linked to the waypoints asked for (nothing is stored of
    it). Each item has its outings (count, first and last day), the title and link
    of the most recent one, the c2c waypoints those outings go through, and its
    `match`: the c2c route it is, or `null` when none is sure. Cached as
    `/partner-outings`.
    """
    raw = {
        'w': w,
        'r': r,
        'all': all_,
        'act': act,
        'sources': sources,
        'date': date,
        'pl': pl,
        'limit': limit,
        'offset': offset,
    }
    try:
        params = parse_route_params(raw)
    except InvalidParam as e:
        return _invalid(e.name, e.description)
    with request_session() as session:
        answer = list_partner_routes(session, params)
    response.headers['Cache-Control'] = CACHE_CONTROL
    return answer


def partner_outings_sources():
    """Return the health of the partner sources."""
    with request_session() as session:
        return list_sources(session)


def partner_outing_track(
    response: Response,
    id: Annotated[
        str,
        Path(description='The id of a listing item: `<source>:<id on the source>`.'),
    ],
):
    """Return the GPX track of a partner outing: a GeoJSON Feature (EPSG:4326).

    Its points only (the times, heart rates and names of the file are never
    kept), simplified when longer than 2000 points; `properties` give the
    report, the GPX file, the author, the `attribution` to show and the
    `licence`. 404 when the outing has no track (yet).
    """
    with request_session() as session:
        feature = read_track(session, id)
    if feature is None:
        return http_error(HTTPNotFound('no track for this outing'))
    response.headers['Cache-Control'] = f'public, max-age={TRACK_CACHE_SECONDS}'
    return feature


def _invalid(name, description=None):
    return error_response(
        [('querystring', name, description or f'invalid {name}')], 400
    )


partner_outings.described = True
partner_outings.response_schema = PartnerOutings
partner_routes.described = True
partner_routes.response_schema = PartnerRoutes
partner_outings_sources.described = True
partner_outings_sources.response_schema = PartnerSources
partner_outing_track.described = True
partner_outing_track.response_schema = PartnerTrack
