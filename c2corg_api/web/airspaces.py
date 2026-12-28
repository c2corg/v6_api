"""The airspaces, for the map layer and the pages (c2corg/c2c_ui#5359)."""
# Harvested weekly from openAIP (airspaces.openaip): the tiles follow the
# rows, cached in Redis by the tile and the version of the rows. The airspaces
# of a box, for the notice of those a flight crosses, are read as they are
# asked (an indexed query over a small box), tagged with what is answered.

import hashlib
import json
import logging
import math
from typing import Annotated

from fastapi import Path, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from c2corg_api import caching
from c2corg_api.airspaces.features import MAX_SPAN, feature_collection
from c2corg_api.airspaces.tiles import MAX_ZOOM, tile, version
from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.request import parse_if_none_match
from c2corg_api.web.responses.airspaces import AIRSPACE_TILE, MEDIA_TYPE, Airspaces

log = logging.getLogger(__name__)

# the airspaces change once a week at most: a browser or a proxy keeps a tile
# a day, revalidated with its ETag after that
CACHE_CONTROL = 'public, max-age=86400'
EXPIRATION = 86400
# far under the 5 decimals of a coordinate (about a meter)
SPAN_TOLERANCE = 1e-9

Zoom = Annotated[int, Path(ge=0, le=MAX_ZOOM, description='The zoom level.')]
Column = Annotated[int, Path(ge=0, description='The column of the tile (XYZ).')]
Row = Annotated[int, Path(ge=0, description='The row of the tile (XYZ).')]
Bbox = Annotated[
    str,
    Query(
        description='`minx,miny,maxx,maxy` (WGS84, EPSG:4326), at most '
        f'{MAX_SPAN} degrees wide and high.'
    ),
]


def include(app):
    """Add the routes of this module to the FastAPI application."""
    # described in the OpenAPI document (see web.openapi)
    airspace_tile.described = True
    airspaces.described = True
    airspaces.response_schema = Airspaces
    app.add_api_route(
        '/airspaces',
        airspaces,
        methods=['GET', 'HEAD'],
        operation_id=airspaces.__name__,
        summary='List the airspaces over a box, as GeoJSON',
        tags=[tags.MAP_LAYERS],
    )
    app.add_api_route(
        '/airspaces/tiles/{z}/{x}/{y}.mvt',
        airspace_tile,
        methods=['GET', 'HEAD'],
        operation_id=airspace_tile.__name__,
        summary='Get a vector tile of the airspaces',
        tags=[tags.MAP_LAYERS],
    )


def airspaces(request: Request, response: Response, bbox: Bbox):
    """Return the airspaces (openAIP) over a box, as a GeoJSON FeatureCollection."""
    box = _bbox(bbox)
    if box is None:
        return error_response([('querystring', 'bbox', 'invalid bbox')])
    # with a margin for the rounding of the subtraction: 8.3 - 5.3 is
    # 3.000000000000001
    span = MAX_SPAN + SPAN_TOLERANCE
    if box[2] - box[0] > span or box[3] - box[1] > span:
        return error_response(
            [('querystring', 'bbox', f'wider than {MAX_SPAN} degrees')]
        )
    try:
        with request_session() as session:
            data = feature_collection(session, box)
    except SQLAlchemyError:
        log.exception('Reading the airspaces failed')
        return http_error(HTTPServiceUnavailable('the airspaces are not available'))
    # the tag of the airspaces answered, as for the tiles: one read, so a
    # harvest committed meanwhile cannot give an answer the tag of another
    content = json.dumps(data, sort_keys=True, separators=(',', ':'))
    etag = f'"{hashlib.sha256(content.encode()).hexdigest()[:32]}"'
    if etag.strip('"') in parse_if_none_match(request.headers.get('If-None-Match')):
        return Response(
            status_code=304, headers={'ETag': etag, 'Cache-Control': CACHE_CONTROL}
        )
    response.headers['Cache-Control'] = CACHE_CONTROL
    response.headers['ETag'] = etag
    return data


def airspace_tile(request: Request, z: Zoom, x: Column, y: Row):
    """Return a tile of the airspaces (openAIP), as a Mapbox vector tile."""
    size = 2**z
    for name, value in (('x', x), ('y', y)):
        if value >= size:
            return error_response(
                [('path', name, f'outside the {size} tiles of zoom {z}')]
            )
    try:
        with request_session() as session:
            key = f'{z}/{x}/{y}:{version(session)}'
            content = caching.get_or_create(
                caching.cache_airspace_tiles,
                key,
                lambda: tile(session, z, x, y),
                expiration_time=EXPIRATION,
            )
    except SQLAlchemyError:
        log.exception('Reading the airspaces failed')
        return http_error(HTTPServiceUnavailable('the airspaces are not available'))
    # the tag of the bytes answered, not of the key: a harvest committed
    # between reading the version and drawing the tile cannot give one tag
    # to two tiles
    etag = f'"{hashlib.sha256(content).hexdigest()[:32]}"'
    headers = {'ETag': etag, 'Cache-Control': CACHE_CONTROL}
    if etag.strip('"') in parse_if_none_match(request.headers.get('If-None-Match')):
        return Response(status_code=304, headers=headers)
    return Response(content, media_type=MEDIA_TYPE, headers=headers)


# the answer, for the OpenAPI document (web.responses)
airspace_tile.raw_answer = AIRSPACE_TILE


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
