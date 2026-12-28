"""The avalanche bulletins of the EAWS regions, as CAAML v6 JSON."""
# The French massifs from Météo-France (c2corg/v6_api#2681), whose numbers are
# the EAWS region ids FR-01 to FR-74; the regions of the Alps and the Pyrenees
# whose services publish CAAML v6 (#2683). Harvested by the scheduler (#2682):
# the latest ones, and those of a day (#2686), the day they are valid for as
# the EAWS services name their files.

import logging
from typing import Annotated

from fastapi import Path, Query, Response
from sqlalchemy.exc import SQLAlchemyError

from c2corg_api.avalanche_bulletins import meteofrance, region_ids
from c2corg_api.avalanche_bulletins.cache import UpstreamError
from c2corg_api.avalanche_bulletins.regions import (
    UnknownRegion,
    day_bulletins,
    is_known_region,
    is_over,
    latest_bulletins,
    stored_latest,
)
from c2corg_api.httpexceptions import HTTPNotFound, HTTPServiceUnavailable
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.avalanche_params import INVALID_DATE, REGION_ID_SCHEMA, parse_day
from c2corg_api.web.db import request_session
from c2corg_api.web.errors import error_response
from c2corg_api.web.params import Lang
from c2corg_api.web.responses.avalanche_bulletins import (
    BULLETIN_PDF,
    AvalancheBulletins,
)

log = logging.getLogger(__name__)

REGION = (
    'The EAWS region id: `FR-03` (a massif of Météo-France), `CH-4231`, '
    '`AT-07-14-01`... or a region holding others (`CH`).'
)

# checked by the views (400): a pattern would answer FastAPI's 422
RegionQuery = Annotated[
    str | None,
    Query(description=f'Required. {REGION}', json_schema_extra=REGION_ID_SCHEMA),
]
RegionPath = Annotated[
    str, Path(description=REGION, json_schema_extra=REGION_ID_SCHEMA)
]
Day = Annotated[
    str | None,
    Query(
        alias='date',
        description='`latest` (the default), or the day the bulletins are valid '
        'for (YYYY-MM-DD): the bulletin published the evening before, maybe '
        'updated the morning.',
    ),
]
BulletinLang = Annotated[
    Lang | None,
    Query(
        description='The language of the bulletin, if its service publishes it '
        '(else English). Météo-France publishes in French only.'
    ),
]

# the API cache follows the publications, the browsers keep a bulletin briefly
CACHE_CONTROL = 'public, max-age=300'
# the bulletins of a day over do not change anymore
CACHE_CONTROL_OVER = 'public, max-age=604800, immutable'

LATEST = 'latest'


def include(app):
    """Add the routes of this module to the FastAPI application."""
    for path, endpoint, summary in (
        (
            '/avalanche/bulletins',
            avalanche_bulletins,
            'Get the bulletins of a region, as CAAML',
        ),
        (
            '/avalanche/bulletins/{region_id}/pdf',
            avalanche_bulletin_pdf,
            'Get the PDF of the latest bulletin of a French massif',
        ),
    ):
        app.add_api_route(
            path,
            endpoint,
            methods=['GET', 'HEAD'],
            operation_id=endpoint.__name__,
            summary=summary,
            tags=[tags.AVALANCHE_BULLETINS],
        )


def avalanche_bulletins(
    response: Response,
    region: RegionQuery = None,
    day: Day = None,
    lang: BulletinLang = None,
):
    """Return the bulletins of a region, as CAAML v6: the latest, or of a day.

    An empty list without bulletin: out of season, a day not harvested, or a
    region whose bulletins are not read. 404 for an unknown region.
    """
    if not region or not region_ids.is_region_id(region):
        return error_response([('querystring', 'region', 'invalid region')])
    if not day or day == LATEST:
        return _latest(response, region, lang)
    parsed = parse_day(day)
    if parsed is None:
        return error_response([('querystring', 'date', INVALID_DATE)])
    try:
        with request_session() as session:
            if not is_known_region(session, region):
                return _unknown()
            bulletins = day_bulletins(session, region, parsed, lang)
    except SQLAlchemyError:
        log.exception('Reading the stored bulletins of %s failed', region)
        return http_error(
            HTTPServiceUnavailable('the stored bulletins are not available')
        )
    # not an empty list: the day may be harvested later
    response.headers['Cache-Control'] = (
        CACHE_CONTROL_OVER if bulletins and is_over(parsed) else CACHE_CONTROL
    )
    return {'bulletins': bulletins}


def _latest(response, region, lang):
    # the session ended before a fetch: a slow service holds no connection
    try:
        with request_session() as session:
            if not is_known_region(session, region):
                return _unknown()
            bulletins = stored_latest(session, region, lang)
    except SQLAlchemyError:
        log.exception('Reading the region %s failed', region)
        return http_error(
            HTTPServiceUnavailable('the stored bulletins are not available')
        )
    try:
        if not bulletins:
            bulletins = latest_bulletins(region, lang)
    except UnknownRegion:
        bulletins = []
    except UpstreamError:
        return http_error(HTTPServiceUnavailable('the bulletin service did not answer'))
    response.headers['Cache-Control'] = CACHE_CONTROL
    return {'bulletins': bulletins}


def avalanche_bulletin_pdf(region_id: RegionPath):
    """Return the official PDF of the last bulletin of a French massif."""
    if not region_ids.is_region_id(region_id):
        return error_response([('querystring', 'region_id', 'invalid region_id')])
    massif = meteofrance.massif_of(region_id)
    if massif is None:
        return http_error(HTTPNotFound('no PDF bulletin for this region'))
    try:
        content = meteofrance.pdf(massif)
    except UpstreamError:
        return http_error(HTTPServiceUnavailable('Météo-France did not answer'))
    if content is None:
        return http_error(HTTPNotFound('no avalanche bulletin for this region now'))
    return Response(
        content,
        media_type='application/pdf',
        headers={
            'Cache-Control': CACHE_CONTROL,
            'Content-Disposition': f'inline; filename="BRA-{region_id}.pdf"',
        },
    )


def _unknown():
    return http_error(HTTPNotFound('unknown avalanche region'))


for endpoint in (avalanche_bulletins, avalanche_bulletin_pdf):
    # described in the OpenAPI document (see web.openapi)
    endpoint.described = True

# the answers, for the OpenAPI document (web.responses), and the PDF
avalanche_bulletins.response_schema = AvalancheBulletins
avalanche_bulletin_pdf.raw_answer = BULLETIN_PDF
# checked by the view: said required in the OpenAPI document
avalanche_bulletins.required_query = ('region',)
