"""The outings of the partner sites, merged with those of c2c."""
# The parameters are read as strings and checked together by
# views.partner_outings (the date window and the rating interval are checked
# as a whole): an invalid one is a 400 `invalid <name>` in the error envelope.

from typing import Annotated

from fastapi import Path, Query, Response

from c2corg_api.httpexceptions import HTTPNotFound
from c2corg_api.views.partner_outings import (
    DEFAULT_DAYS,
    DEFAULT_LIMIT,
    MAX_LIMIT,
    MAX_SPAN_DAYS,
    ROUTE_PARAMS,
    TRACK_CACHE_SECONDS,
    InvalidParam,
    list_partner_outings,
    list_partner_routes,
    list_sources,
    parse_params,
    read_track,
)
from c2corg_api.web.answers import http_error
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response

CACHE_CONTROL = 'public, max-age=120'

Text = str | None


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint in (
        ('/partner-outings', partner_outings),
        ('/partner-outings/sources', partner_outings_sources),
        ('/partner-routes', partner_routes),
        ('/partner-outings/{id}/track', partner_outing_track),
    ):
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            tags=['partner-outings'],
        )


def partner_outings(
    response: Response,
    a: Annotated[Text, Query(description='Area ids, comma separated.')] = None,
    bbox: Annotated[
        Text, Query(description='`xmin,ymin,xmax,ymax` in EPSG:3857.')
    ] = None,
    date: Annotated[
        Text,
        Query(
            description='`YYYY-MM-DD` or `start,end` (at most '
            f'{MAX_SPAN_DAYS} days apart): the last {DEFAULT_DAYS} days by default.'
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
    r: Annotated[
        Text,
        Query(
            description='A c2c route id: its outings, and the partner '
            'outings of the partner routes matched to it.'
        ),
    ] = None,
    w: Annotated[
        Text,
        Query(
            description='A c2c waypoint id: the outings of its routes, '
            'and the partner outings of the partner routes matched to it (summit '
            'or access).'
        ),
    ] = None,
    pl: Annotated[
        Text,
        Query(description='The language of the titles of c2c and of the areas.'),
    ] = None,
    limit: Annotated[
        Text, Query(description=f'1 to {MAX_LIMIT}: {DEFAULT_LIMIT} by default.')
    ] = None,
    offset: Annotated[Text, Query(description='The first result, from 0.')] = None,
):
    """Return the outings of the partner sites and of c2c, newest first.

    The answer is cached twice, in Redis (120 s) and by the clients
    (`Cache-Control: max-age=120`): a new harvest can take up to about 4
    minutes to show.
    """
    raw = {
        'a': a,
        'bbox': bbox,
        'date': date,
        'act': act,
        'trat': trat,
        'steep': steep,
        'sources': sources,
        'r': r,
        'w': w,
        'pl': pl,
        'limit': limit,
        'offset': offset,
    }
    try:
        params = parse_params(raw)
    except InvalidParam as e:
        return _invalid(e.name)
    with request_session() as session:
        answer = list_partner_outings(session, params)
    response.headers['Cache-Control'] = CACHE_CONTROL
    return answer


def partner_routes(
    response: Response,
    a: Annotated[Text, Query(description='Area ids, comma separated.')] = None,
    bbox: Annotated[
        Text, Query(description='`xmin,ymin,xmax,ymax` in EPSG:3857.')
    ] = None,
    act: Annotated[Text, Query(description='Activities, comma separated.')] = None,
    sources: Annotated[
        Text, Query(description='Partner sources, comma separated: all by default.')
    ] = None,
    r: Annotated[Text, Query(description='A c2c route id the routes match.')] = None,
    w: Annotated[
        Text, Query(description='A c2c waypoint id (summit, access) they match.')
    ] = None,
    pl: Annotated[Text, Query(description='The language of the areas.')] = None,
    limit: Annotated[
        Text, Query(description=f'1 to {MAX_LIMIT}: {DEFAULT_LIMIT} by default.')
    ] = None,
    offset: Annotated[Text, Query(description='The first result, from 0.')] = None,
):
    """Return the routes of the partner sites, the latest outing first.

    Partner routes only (the c2c routes are the documents): each item is the
    route reference of the outings, with its activities, geometry, areas, the
    number and date of its outings, and the c2c documents it is matched to.
    Cached as `/partner-outings`.
    """
    raw = {
        'a': a,
        'bbox': bbox,
        'act': act,
        'sources': sources,
        'r': r,
        'w': w,
        'pl': pl,
        'limit': limit,
        'offset': offset,
    }
    try:
        params = parse_params(raw, ROUTE_PARAMS)
    except InvalidParam as e:
        return _invalid(e.name)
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


def _invalid(name):
    return error_response([('querystring', name, f'invalid {name}')], 400)


partner_outings.described = True
partner_outings.response_schema = 'PartnerOutings'
partner_routes.described = True
partner_routes.response_schema = 'PartnerRoutes'
partner_outings_sources.described = True
partner_outings_sources.response_schema = 'PartnerSources'
partner_outing_track.described = True
partner_outing_track.response_schema = 'PartnerTrack'
