"""The airspaces as vector tiles, for the map layer (c2corg/c2c_ui#5359)."""
# Harvested weekly from openAIP (airspaces.openaip): the tiles follow the
# rows, cached in Redis by the tile and the version of the rows.

import hashlib
import logging
from typing import Annotated

from fastapi import Path, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from c2corg_api import caching
from c2corg_api.airspaces.tiles import MAX_ZOOM, tile, version
from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.request import parse_if_none_match
from c2corg_api.web.responses.airspaces import AIRSPACE_TILE, MEDIA_TYPE

log = logging.getLogger(__name__)

# the airspaces change once a week at most: a browser or a proxy keeps a tile
# a day, revalidated with its ETag after that
CACHE_CONTROL = 'public, max-age=86400'
EXPIRATION = 86400

Zoom = Annotated[int, Path(ge=0, le=MAX_ZOOM, description='The zoom level.')]
Column = Annotated[int, Path(ge=0, description='The column of the tile (XYZ).')]
Row = Annotated[int, Path(ge=0, description='The row of the tile (XYZ).')]


def include(app):
    """Add the route of this module to the FastAPI application."""
    # described in the OpenAPI document (see web.openapi)
    airspace_tile.described = True
    app.add_api_route(
        '/airspaces/tiles/{z}/{x}/{y}.mvt',
        airspace_tile,
        methods=['GET', 'HEAD'],
        operation_id=airspace_tile.__name__,
        summary='Get a vector tile of the airspaces',
        tags=[tags.MAP_LAYERS],
    )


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
