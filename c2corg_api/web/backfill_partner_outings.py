"""TEMPORARY: where the backfill of the partner outings is (c2corg/v6_api#2763).

Delete with the other `backfill_*` files. `GET /partner-outings/backfill`:
per source the walk (status, cursor, floor, steps) and what it stored (outings,
routes, waypoint links, GPX files). Read only, no secret.
"""

from fastapi import Response

from c2corg_api.jobs.backfill_partner_outings import report
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.db import request_session


def include(app):
    app.add_api_route(
        '/partner-outings/backfill',
        partner_outings_backfill,
        methods=['GET', 'HEAD'],
        operation_id='partner_outings_backfill',
        summary='Follow the backfill of the partner outings',
        tags=[tags.PARTNER_SITES],
    )


def partner_outings_backfill(response: Response):
    """Return {sources}: the progress of the temporary backfill, by source."""
    response.headers['Cache-Control'] = 'no-cache'
    with request_session() as session:
        return {'sources': report(session)}
