"""The breached passwords of a SHA-1 prefix, to warn when a password is set."""
# The UI hashes the password typed (SHA-1) and asks this route for the
# suffixes of its first 5 characters (the range API of Have I Been Pwned,
# k-anonymity): the password never leaves the browser, the address of the
# user never reaches HIBP. The UI warns, it does not refuse (ASVS V2.1.7).

import logging
from typing import Annotated

import requests
from fastapi import Path, Request, Response

from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.security.rate_limiting import (
    pwned_range_limited,
    rate_limited,
    too_many_requests,
)
from c2corg_api.web import openapi_tags as tags
from c2corg_api.web.answers import http_error
from c2corg_api.web.responses.users import PWNED_RANGE

log = logging.getLogger(__name__)

RANGE_URL = 'https://api.pwnedpasswords.com/range/{}'
TIMEOUT = 3
# a range changes when HIBP adds a breach: a day in the cache of the browser
# (private: the CORS headers of the answer depend on the origin)
CACHE_CONTROL = 'private, max-age=86400'

Prefix = Annotated[str, Path(pattern='^[0-9A-F]{5}$')]


def include(app):
    """Add the route of this module to the FastAPI application."""
    app.add_api_route(
        '/users/pwned_range/{prefix}',
        pwned_range,
        methods=['GET', 'HEAD'],
        operation_id='pwned_range',
        summary='List the breached passwords of a SHA-1 prefix',
        tags=[tags.ACCOUNT],
    )


@rate_limited('pwned_range')
def pwned_range(request: Request, prefix: Prefix):
    """Return the suffixes of the breached passwords of a SHA-1 prefix."""
    # as HIBP answers: a `SUFFIX:COUNT` line per password, padded with lines
    # of count 0 so that the size tells nothing
    client = request.client.host if request.client else None
    retry_after = pwned_range_limited(request.app.state.settings, client)
    if retry_after:
        return http_error(too_many_requests(retry_after))
    try:
        answer = requests.get(
            RANGE_URL.format(prefix),
            headers={'Add-Padding': 'true', 'User-Agent': 'camptocamp.org API'},
            timeout=TIMEOUT,
        )
        answer.raise_for_status()
    except requests.RequestException:
        log.warning('Breached passwords range unavailable', exc_info=True)
        return http_error(HTTPServiceUnavailable('Breached passwords unavailable'))
    return Response(
        answer.text,
        media_type='text/plain',
        headers={'Cache-Control': CACHE_CONTROL},
    )


# described in the OpenAPI document (see web.openapi)
pwned_range.described = True
# its answer, plain text (web.responses)
pwned_range.raw_answer = PWNED_RANGE
