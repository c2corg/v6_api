"""The EAWS micro-regions: their list, and their polygons as GeoJSON."""
# Served by the API, not the UI (c2corg/c2c_ui#5171, which only draws them):
# answering "which avalanche region is a route/outing in" (#2685) needs
# PostGIS, server-side (see avalanche_bulletins.region_polygons,
# regions_for_geometry). Harvested weekly from the EAWS country files.

import hashlib
import logging
import math
from datetime import datetime
from typing import Annotated

from fastapi import Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from c2corg_api import caching
from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.avalanche_bulletins.region_polygons import feature_collection, version
from c2corg_api.avalanche_bulletins.regions import region_list
from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.avalanche_params import INVALID_DATE, parse_day
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.params import Lang
from c2corg_api.web.request import parse_if_none_match
from c2corg_api.web.responses.avalanche_regions import (
    AvalancheRegionPolygons,
    AvalancheRegions,
)

log = logging.getLogger(__name__)

# the polygons change at most a few times a season: a browser or a proxy
# keeps an answer an hour, revalidated with its ETag after that
CACHE_CONTROL = 'public, max-age=3600'
EXPIRATION = 3600

Day = Annotated[
    str | None,
    Query(
        alias='date',
        description='The day the regions are valid on (YYYY-MM-DD), default today.',
    ),
]
Bbox = Annotated[
    str | None,
    Query(description='`minx,miny,maxx,maxy` (WGS84, EPSG:4326).'),
]
Simplified = Annotated[
    bool,
    Query(
        description='Generalized polygons, for display: `ST_CoverageSimplify` '
        'per source file when the coverage is valid, else '
        '`ST_SimplifyPreserveTopology` (default: the full ones).'
    ),
]
RegionLang = Annotated[
    Lang | None,
    Query(description='The language of `name`, else English, else the region id.'),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint, summary, schema in (
        (
            '/avalanche/regions',
            avalanche_regions,
            'List the EAWS micro-regions of today',
            AvalancheRegions,
        ),
        (
            '/avalanche/regions/polygons',
            avalanche_region_polygons,
            'Get the EAWS micro-regions, as GeoJSON',
            AvalancheRegionPolygons,
        ),
    ):
        # described in the OpenAPI document (see web.openapi)
        endpoint.described = True
        endpoint.response_schema = schema
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tags.AVALANCHE_BULLETINS],
        )


def avalanche_regions(request: Request, response: Response, lang: RegionLang = None):
    """Return the EAWS micro-regions valid today, without their geometry.

    Sorted by id, with or without a bulletin: a point inside each, its box and
    the service publishing its danger.
    """
    day = _today()
    lang = lang or 'en'
    try:
        with request_session() as session:
            # the version of the code too: the services are its own
            data_version = version(session, day, None, False)
            key = f'{caching.CACHE_VERSION}:list:{day}:{lang}:{data_version}'
            return _answer(
                request,
                response,
                key,
                lambda: {'regions': region_list(session, day, lang)},
            )
    except SQLAlchemyError:
        return _unavailable()


def avalanche_region_polygons(
    request: Request,
    response: Response,
    date_param: Day = None,
    bbox: Bbox = None,
    simplified: Simplified = False,
    lang: RegionLang = None,
):
    """Return the EAWS micro-regions valid on a day, as a GeoJSON FeatureCollection."""
    day = parse_day(date_param) if date_param else _today()
    if day is None:
        return error_response([('querystring', 'date', INVALID_DATE)])
    box = None
    if bbox:
        box = _bbox(bbox)
        if box is None:
            return error_response([('querystring', 'bbox', 'invalid bbox')])
    lang = lang or 'en'
    try:
        with request_session() as session:
            data_version = version(session, day, box, simplified)
            # the version of the code too: the names are chosen by it
            parts = (
                caching.CACHE_VERSION,
                'polygons',
                day,
                box,
                simplified,
                lang,
                data_version,
            )
            return _answer(
                request,
                response,
                ':'.join(map(str, parts)),
                lambda: feature_collection(session, day, box, simplified, lang),
            )
    except SQLAlchemyError:
        return _unavailable()


def _answer(request, response, key, creator):
    # the answer of a key, which changes with the data: its ETag too
    data = caching.get_or_create(
        caching.cache_avalanche_regions, key, creator, expiration_time=EXPIRATION
    )
    sent = parse_if_none_match(request.headers.get('If-None-Match'))
    etag = f'"{hashlib.sha256(key.encode()).hexdigest()[:32]}"'
    if etag.strip('"') in sent:
        return Response(
            status_code=304, headers={'ETag': etag, 'Cache-Control': CACHE_CONTROL}
        )
    response.headers['Cache-Control'] = CACHE_CONTROL
    response.headers['ETag'] = etag
    return data


def _unavailable():
    log.exception('Reading the avalanche regions failed')
    return http_error(HTTPServiceUnavailable('the avalanche regions are not available'))


def _today():
    return datetime.now(CET).date()


def _bbox(value):
    parts = value.split(',')
    if len(parts) != 4:
        return None
    try:
        xmin, ymin, xmax, ymax = (float(part) for part in parts)
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in (xmin, ymin, xmax, ymax)):
        return None
    if xmin >= xmax or ymin >= ymax:
        return None
    if not (-180 <= xmin <= 180 and -180 <= xmax <= 180):
        return None
    if not (-90 <= ymin <= 90 and -90 <= ymax <= 90):
        return None
    return (xmin, ymin, xmax, ymax)
