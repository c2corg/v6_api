"""The danger and the snow of the avalanche regions, day by day."""

import logging
from datetime import datetime
from typing import Annotated

from fastapi import Query
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from c2corg_api.avalanche_bulletins import days, region_ids
from c2corg_api.avalanche_bulletins.cache import CET
from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.avalanche_params import INVALID_DATE, parse_day
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.responses.avalanche_days import AvalancheDays

log = logging.getLogger(__name__)

# a past day can be corrected, or harvested late: never `immutable`
CACHE_CONTROL = 'public, max-age=300'

LATEST = 'latest'
# the days of a period at most: of all the regions, and of some
MAX_DAYS = 14
MAX_DAYS_OF_REGIONS = 366
MAX_REGIONS = 20

Text = str | None


def include(app):
    """Add the route of this module to the FastAPI application."""
    # described in the OpenAPI document (see web.openapi)
    avalanche_days.described = True
    avalanche_days.response_schema = AvalancheDays
    app.add_api_route(
        '/avalanche/days',
        avalanche_days,
        methods=['GET', 'HEAD'],
        operation_id=avalanche_days.__name__,
        summary='Get the danger and the snow of the regions by day',
        tags=[tags.AVALANCHE_BULLETINS],
    )


def avalanche_days(
    date: Annotated[
        Text,
        Query(
            description='`latest` (the default) or `YYYY-MM-DD`; not with `from` '
            'and `to`.'
        ),
    ] = None,
    date_from: Annotated[
        Text,
        Query(
            alias='from',
            description='The first day of a period (YYYY-MM-DD), with `to`.',
        ),
    ] = None,
    date_to: Annotated[
        Text,
        Query(
            alias='to',
            description='The last day of a period (YYYY-MM-DD), with `from`: at most '
            f'{MAX_DAYS} days for all the regions, {MAX_DAYS_OF_REGIONS} with '
            '`regions`. Days to come are accepted.',
        ),
    ] = None,
    regions: Annotated[
        Text,
        Query(
            description='Regions, or regions holding others (`CH`), comma '
            f'separated, at most {MAX_REGIONS}: all by default.'
        ),
    ] = None,
    include_: Annotated[
        Text,
        Query(
            alias='include',
            description='`danger` (the default), `snow`, or both, comma separated. '
            '`date=latest` is about the danger only.',
        ),
    ] = None,
):
    """Return a row by region and day, sorted by date then region.

    A region without any of the data asked for a day has no row that day. The
    date does not mean the same for both data: `danger` is that of the day a
    bulletin is *valid for* (often tomorrow), `snow` that of the day the snow
    *fell or was measured*.

    `date=latest`: per region, the newest day whose bulletin ended less than 2
    days ago. A row may therefore be over (`danger.validEnd` in the past) and
    the days differ between regions.
    """
    include = _split(include_) or [days.DANGER]
    if not set(include) <= set(days.INCLUDES):
        return _invalid('include', 'invalid include')
    include = tuple(name for name in days.INCLUDES if name in include)
    ids = tuple(sorted(set(_split(regions))))
    if not all(region_ids.is_region_id(i) for i in ids):
        return _invalid('regions', 'invalid regions')
    if len(ids) > MAX_REGIONS:
        return _invalid('regions', f'more than {MAX_REGIONS} regions')

    since = to = None
    if date_from or date_to:
        if date:
            return _invalid('date', 'not with from and to')
        if not date_from:
            return _invalid('from', 'required with to')
        if not date_to:
            return _invalid('to', 'required with from')
        since, to = parse_day(date_from), parse_day(date_to)
        if since is None:
            return _invalid('from', INVALID_DATE)
        if to is None:
            return _invalid('to', INVALID_DATE)
        if since > to:
            return _invalid('from', 'after to')
        limit = MAX_DAYS_OF_REGIONS if ids else MAX_DAYS
        if (to - since).days >= limit:
            return _invalid('from', f'more than {limit} days')
    elif date and date != LATEST:
        since = to = parse_day(date)
        if since is None:
            return _invalid('date', INVALID_DATE)
    elif include != (days.DANGER,):
        return _invalid('include', 'date=latest has the danger only')

    try:
        with request_session() as session:
            if since is None:
                rows = days.latest(session, ids, _now())
            else:
                rows = days.period(session, since, to, ids, include)
    except SQLAlchemyError:
        log.exception('Reading the avalanche days failed')
        return http_error(HTTPServiceUnavailable('the stored data are not available'))
    # as it is: thousands of rows, that FastAPI would otherwise walk again
    return JSONResponse({'days': rows}, headers={'Cache-Control': CACHE_CONTROL})


def _split(value):
    # an empty value is no value
    return [v for v in (value or '').split(',') if v]


def _invalid(name, description):
    return error_response([('querystring', name, description)])


def _now():
    return datetime.now(CET)
