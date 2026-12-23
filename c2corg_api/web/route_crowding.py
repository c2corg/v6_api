"""The crowding of a route by month: the box "When to go" (c2corg/c2c_ui#5765)."""
# Read from the materialized view route_month_crowding, computed again every
# night (jobs/route_crowding.py).

import logging
from typing import Annotated

from fastapi import Path, Response
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.db import request_session
from c2corg_api.web.responses.route_crowding import RouteCrowding

log = logging.getLogger(__name__)

# the view changes once a night
CACHE_CONTROL = 'public, max-age=21600'

RouteId = Annotated[int, Path(ge=0, description='The route id.')]

QUERY = text(
    'SELECT month, outings, frequentation_quiet, frequentation_some, '
    'frequentation_crowded, frequentation_overcrowded, in_season, '
    'route_outings, route_rated, route_rank FROM guidebook.route_month_crowding '
    'WHERE route_id = :id ORDER BY month'
)


def include(app):
    """Add the route of this module to the FastAPI application."""
    # described in the OpenAPI document (see web.openapi)
    route_crowding.described = True
    app.add_api_route(
        '/routes/{id:int}/crowding',
        route_crowding,
        methods=['GET', 'HEAD'],
        operation_id=route_crowding.__name__,
        summary='Get how crowded a route is, by month',
        tags=[tags.DOCUMENTS],
    )


def route_crowding(response: Response, id: RouteId):
    """Return the outings of a route by month, and how crowded they say it was."""
    try:
        with request_session() as session:
            rows = session.execute(QUERY, {'id': id}).mappings().all()
    except SQLAlchemyError:
        log.exception('Reading the crowding of a route failed')
        return http_error(HTTPServiceUnavailable('the crowding is not available'))
    response.headers['Cache-Control'] = CACHE_CONTROL
    return crowding_answer(rows)


def crowding_answer(rows):
    """Build the answer from the rows of a route (none: fewer than 20 outings)."""
    first = rows[0] if rows else None
    return {
        'outings': first['route_outings'] if first else 0,
        'rated': first['route_rated'] if first else 0,
        'rank': first['route_rank'] if first else None,
        'months': [
            {
                'month': row['month'],
                'outings': row['outings'],
                'frequentation': {
                    level: row[f'frequentation_{level}']
                    for level in ('quiet', 'some', 'crowded', 'overcrowded')
                },
                'in_season': row['in_season'],
            }
            for row in rows
        ],
    }


# its answer (web.responses)
route_crowding.response_schema = RouteCrowding
