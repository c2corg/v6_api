"""The OpenAPI document of the routes with typed parameters, and its UIs."""
# Off by default (setting `api.openapi`). Only the routes whose endpoint is
# marked `described` are in it: the others still read their parameters in
# the view classes, so FastAPI knows nothing of them (#2512). When on, the
# document is served at /openapi.json, Swagger UI at /docs and ReDoc at
# /redoc (#2878).

import copy
import logging
import re
import warnings
from importlib import metadata, resources
from urllib.parse import urlsplit

from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute
from pydantic.json_schema import PydanticJsonSchemaWarning, models_json_schema

from c2corg_api.security.rate_limiting import BUCKETS
from c2corg_api.views import cors_policy
from c2corg_api.web import responses
from c2corg_api.web.openapi_tags import TAGS

log = logging.getLogger(__name__)


def enabled(settings):
    """Whether the API serves its OpenAPI document."""
    return str(settings.get('api.openapi', '')).lower() in ('true', '1', 'yes', 'on')


def described_routes(app, excluded=()):
    """Return the routes of the OpenAPI document."""
    return [
        _without_head(route)
        for route in app.router.routes
        if isinstance(route, APIRoute)
        and getattr(route.endpoint, 'described', False)
        and not isinstance(route, excluded)
    ]


def _without_head(route):
    # HEAD answers as GET does, as on every HTTP server: described once
    route = copy.copy(route)
    route.methods = route.methods - {'HEAD'}
    return route


# the error envelope the API answers, as Cornice did (web.errors): for the
# refusals (403...) and the errors of the rules of the API (#2546)
ERRORS = {
    'title': 'Errors',
    'type': 'object',
    'required': ['status', 'errors'],
    'properties': {
        'status': {'type': 'string', 'enum': ['error']},
        'errors': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'location': {
                        'type': 'string',
                        'description': '`body` or `header`.',
                    },
                    'name': {
                        'type': 'string',
                        'description': 'The field, e.g. `locales.0.title`.',
                    },
                    'description': {'description': 'The message.'},
                },
            },
        },
    },
}
# a valid body that breaks a rule of the API (an association...), and the
# other refusals of the checks of a write (an unknown id, a disallowed Origin)
_REFUSED = {
    'description': 'Not allowed by the rules of the API, or refused by the '
    'checks of the route (e.g. an unknown document, a disallowed `Origin`).',
    'content': {
        'application/json': {'schema': {'$ref': '#/components/schemas/Errors'}}
    },
}
# an invalid body, as FastAPI answers it
_INVALID = {
    'description': 'Validation Error',
    'content': {
        'application/json': {
            'schema': {'$ref': '#/components/schemas/HTTPValidationError'}
        }
    },
}


def error_responses(document):
    """Add the error envelope of the API to the schemas."""
    # the invalid parameters are FastAPI's 422, as it describes them
    schemas = document.setdefault('components', {}).setdefault('schemas', {})
    schemas['Errors'] = ERRORS
    return document


def document_responses(document, routes):
    """Describe the answers of the routes, from their models."""
    # the endpoint names the model of its answer as `response_schema`
    # (web.responses): its schema, and those of the models it uses, are
    # added to the components
    _raw_answers(document, routes)
    described = [r for r in routes if getattr(r.endpoint, 'response_schema', None)]
    if not described:
        return document
    refs, schemas = responses.components(
        [route.endpoint.response_schema for route in described]
    )
    document.setdefault('components', {}).setdefault('schemas', {}).update(schemas)
    for route in described:
        schema = refs[route.endpoint.response_schema]
        for method in route.methods:
            operation = document['paths'][route.path_format][method.lower()]
            operation['responses']['200']['content'] = {
                'application/json': {'schema': schema}
            }
    return document


def _raw_answers(document, routes):
    """Describe the answers that are not JSON (`raw_answer`: a RawAnswer)."""
    # FastAPI writes a 200 `application/json: {}` for every route: replaced
    # by the media type the view answers, or by the redirect it answers
    # instead (no 200 then)
    for route in routes:
        answer = getattr(route.endpoint, 'raw_answer', None)
        if answer is None:
            continue
        for method in route.methods:
            operation = document['paths'][route.path_format][method.lower()]
            others = {
                status: response
                for status, response in operation['responses'].items()
                if status not in ('200', str(answer.status))
            }
            # the answer first, as the 200 it replaces
            operation['responses'] = {str(answer.status): answer.response(), **others}


_PATH_PARAMETER = re.compile(r'{(\w+)(?::(\w+))?}')


def request_bodies(document, routes):
    """Describe the bodies of the write routes, and their path parameters."""
    # The write routes still read their body and their path parameters in
    # their view functions (web.request): their body comes from the schema of
    # their body validator, set as `body_schema` on the endpoint. A write
    # without a body (logout, a deletion...) has no `requestBody`, but its
    # path parameters and the 400 of its checks (the Origin, its validators,
    # its view).
    writes = [r for r in routes if getattr(r.endpoint, 'write', False)]
    with_body = [r for r in writes if r.endpoint.body_schema is not None]
    schemas = document.setdefault('components', {}).setdefault('schemas', {})
    if with_body:
        with warnings.catch_warnings():
            # the DROP default of the schemas (schemas.base) has no JSON
            # value: left out of the document, as pydantic says
            warnings.simplefilter('ignore', PydanticJsonSchemaWarning)
            keys, definitions = models_json_schema(
                [(r.endpoint.body_schema, 'validation') for r in with_body],
                ref_template='#/components/schemas/{model}',
            )
        schemas.update(definitions.get('$defs', {}))
    for route in writes:
        body_schema = route.endpoint.body_schema
        for method in route.methods:
            operation = document['paths'][route.path_format][method.lower()]
            responses = operation['responses']
            if body_schema is not None:
                schema = keys[(body_schema, 'validation')]
                content = {'schema': schema}
                # the examples of the body (web.examples), for "Try it out"
                body_examples = getattr(route.endpoint, 'body_examples', None)
                if body_examples:
                    content['examples'] = copy.deepcopy(body_examples)
                operation['requestBody'] = {
                    'required': True,
                    'content': {'application/json': content},
                }
                # an invalid body (or not JSON)
                responses['422'] = _INVALID
            parameters = list(_path_parameters(route, operation))
            if parameters:
                operation.setdefault('parameters', []).extend(parameters)
            responses['400'] = _REFUSED
    return document


def required_parameters(document, routes):
    """Mark as required the query parameters a view checks itself."""
    # `endpoint.required_query`: FastAPI would answer their absence with its
    # 422, the view answers 400
    for route in routes:
        names = getattr(route.endpoint, 'required_query', ())
        for method in route.methods if names else ():
            operation = document['paths'][route.path_format][method.lower()]
            for parameter in operation['parameters']:
                if parameter['name'] in names:
                    parameter['required'] = True


def _path_parameters(route, operation):
    declared = {p['name'] for p in operation.get('parameters', [])}
    for name, convertor in _PATH_PARAMETER.findall(route.path):
        if name not in declared:
            schema = (
                {'type': 'integer', 'minimum': 0}
                if convertor == 'int'
                else {'type': 'string'}
            )
            yield {'name': name, 'in': 'path', 'required': True, 'schema': schema}


# The token of `POST /users/login`, in the header web.auth parses. An
# `apiKey` scheme, not `http`: the value is `JWT token="<token>"`, which no
# HTTP scheme of OpenAPI describes, and Swagger UI sends it as it is pasted.
SECURITY_SCHEME = 'jwt'
SECURITY_SCHEMES = {
    SECURITY_SCHEME: {
        'type': 'apiKey',
        'in': 'header',
        'name': 'Authorization',
        'description': 'The token answered by `POST /users/login` (`token`, '
        'valid until `expire`; `POST /users/renew` gives a new one), sent as '
        '`Authorization: JWT token="<token>"`. In Swagger UI, paste '
        '`JWT token="<token>"` whole in "Authorize".\n\n'
        'Without a token, or without the role a route requires, the answer is '
        '403. An unknown or expired token is answered 401 on every route, '
        'public ones included.',
    }
}
_ERRORS_CONTENT = {
    'application/json': {'schema': {'$ref': '#/components/schemas/Errors'}}
}
_UNAUTHORIZED = {
    'description': 'Unknown or expired token.',
    'content': _ERRORS_CONTENT,
}
# the 403 of a route, by the role it requires
_FORBIDDEN = {
    'authenticated': {
        'description': 'No token: authentication is required. Also a blocked account.',
        'content': _ERRORS_CONTENT,
    },
    'moderator': {
        'description': 'No token, or the user is not a moderator. Also a '
        'blocked account.',
        'content': _ERRORS_CONTENT,
    },
    'topoguide_or_forum_moderator': {
        'description': 'No token, or the user may not act: a moderator neither '
        'of the topoguide nor of the forum, or not of the side the action is '
        'for (`side`). The author of a removal request cannot validate it, '
        'and nobody validates both of its sides. Also a blocked account.',
        'content': _ERRORS_CONTENT,
    },
}
# the roles above authentication: `x-required-role`, and what heads the
# description of the operation
_ROLES = {
    'moderator': ('moderator', '**Moderator only.**'),
    # the account removals (views.user_removal): checked by the view
    'topoguide_or_forum_moderator': (
        'moderator',
        '**Moderator only**: of the topoguide or of the forum.',
    ),
}


def security_requirements(document, routes):
    """Describe the authentication and the role each operation requires."""
    # from the `permission` of the endpoint (web.documents, web.users...),
    # also read by the route inventory of the contract tests: None for a
    # public route, else `authenticated` or `moderator`. A route whose view
    # checks a role itself tells which one in `required_role`.
    document.setdefault('components', {}).setdefault('securitySchemes', {}).update(
        SECURITY_SCHEMES
    )
    for route in routes:
        permission = getattr(route.endpoint, 'permission', None)
        if not permission:
            continue
        role = getattr(route.endpoint, 'required_role', None) or permission
        for method in route.methods:
            operation = document['paths'][route.path_format][method.lower()]
            operation['security'] = [{SECURITY_SCHEME: []}]
            responses = operation['responses']
            responses['401'] = _UNAUTHORIZED
            responses['403'] = _FORBIDDEN[role]
            if role in _ROLES:
                required_role, note = _ROLES[role]
                operation['x-required-role'] = required_role
                description = operation.get('description')
                operation['description'] = (
                    f'{note}\n\n{description}' if description else note
                )
    return document


# A 429 answers a request over a rate limit, of the API (`x-rate-limit` of
# the operation) or of the proxy in front of it, which may answer it on any
# route: one reusable answer, the guide (`info.description`) tells the rest.
TOO_MANY_REQUESTS = 'TooManyRequests'
_RETRY_AFTER = {
    'description': 'The seconds to wait before retrying: until the window of '
    'the limit reached ends.',
    'schema': {'type': 'integer', 'minimum': 0},
}
_TOO_MANY_REQUESTS = {
    'description': 'Too many requests: over a rate limit of the API (see '
    '`x-rate-limit`) or of the proxy in front of it, which can answer this on '
    'any route (see "Rate limiting" in the guide). Wait, then retry slower.',
    'headers': {'Retry-After': _RETRY_AFTER},
    'content': _ERRORS_CONTENT,
}
# the daily budget of the Navitia calls is spent (views.navitia)
_NAVITIA_BUDGET = {
    'description': 'The public transport searches are unavailable: their daily '
    'budget is spent (`navitia_budget_exceeded`, with `Retry-After`: the next '
    'day, UTC), or it cannot be counted (`navitia_budget_unavailable`).',
    'headers': {
        'Retry-After': {
            'description': 'The seconds until the next day (UTC), when the '
            'budget is spent.',
            'schema': {'type': 'integer', 'minimum': 1},
        }
    },
    'content': _ERRORS_CONTENT,
}


def rate_limits(document, routes, settings):
    """Describe the rate limits of the operations: a 429 and `x-rate-limit`."""
    # from the buckets the endpoint counts in (`rate_limits`: web.documents
    # for the writes, `rate_limited` for the others), with the values of the
    # settings of the deployment (security.rate_limiting.BUCKETS)
    document.setdefault('components', {}).setdefault('responses', {})[
        TOO_MANY_REQUESTS
    ] = _TOO_MANY_REQUESTS
    for route in routes:
        buckets = getattr(route.endpoint, 'rate_limits', ())
        budget = getattr(route.endpoint, 'navitia_budget', False)
        for method in route.methods:
            operation = document['paths'][route.path_format][method.lower()]
            if buckets:
                operation['responses']['429'] = {
                    '$ref': f'#/components/responses/{TOO_MANY_REQUESTS}'
                }
                operation['x-rate-limit'] = [
                    {'bucket': bucket, **BUCKETS[bucket].describe(settings)}
                    for bucket in buckets
                ]
            if budget:
                operation['responses']['503'] = _NAVITIA_BUDGET
    return document


TITLE = 'camptocamp.org API'
# The guide to the rules of the API (authentication, rate limiting, errors...)
# heads the document: Swagger UI and ReDoc render its Markdown (#2878). Package
# data, so that it is in the installed package (the Docker image installs it,
# without docs/); docs/api.md links to it.
GUIDE = 'api_guide.md'
# without the guide (a package built without its data)
FALLBACK_DESCRIPTION = (
    'The API of [camptocamp.org](https://www.camptocamp.org). See the '
    '[guide to the API](https://github.com/c2corg/v6_api/blob/master/docs/api.md).'
)


def description():
    """Return the description of the document: the guide, without its title."""
    # the title is the document's own (`info.title`)
    try:
        guide = resources.files(__package__).joinpath(GUIDE).read_text('utf-8')
    except OSError:
        log.warning('%s not found: the OpenAPI document has no guide', GUIDE)
        return FALLBACK_DESCRIPTION
    lines = guide.lstrip().splitlines()
    if lines and lines[0].startswith('# '):
        lines = lines[1:]
    return '\n'.join(lines).strip() + '\n'


def version(settings):
    """Return the version of the API: of the package, else of the cache."""
    # the version of pyproject.toml; without an installed package (sources
    # run as they are), the commit (cache_version, `version` of
    # config/env.default)
    try:
        return metadata.version('c2corg_api')
    except metadata.PackageNotFoundError:
        return str(settings.get('cache_version') or '0')


def servers(settings):
    """Return the `servers` of the document: the public URL of the API."""
    # where "Try it out" sends its requests (setting `api.openapi.server_url`);
    # without one, the server serving the document
    url = str(settings.get('api.openapi.server_url') or '').strip()
    return [{'url': url}] if url else None


def docs_origins(settings):
    """Return the origin of the public URL of the API, where /docs is."""
    # Browsers send an Origin on the writes of "Try it out", even to the
    # page's own server: the API answers a 400 to an origin it does not
    # allow. Only the pages of the API itself have this origin.
    parts = urlsplit(str(settings.get('api.openapi.server_url') or '').strip())
    if parts.scheme in ('http', 'https') and parts.netloc:
        return (f'{parts.scheme}://{parts.netloc}',)
    return ()


def include(app, excluded=()):
    """Serve /openapi.json with the described routes only, /docs and /redoc."""
    settings = app.state.settings
    cors_policy['docs_origins'] = docs_origins(settings)

    def openapi():
        if app.openapi_schema is None:
            routes = described_routes(app, excluded)
            app.openapi_schema = document_responses(
                request_bodies(
                    error_responses(
                        get_openapi(
                            title=TITLE,
                            version=version(settings),
                            description=description(),
                            servers=servers(settings),
                            routes=routes,
                            # the families of the operations, in their order
                            # (web.openapi_tags)
                            tags=TAGS,
                        )
                    ),
                    routes,
                ),
                routes,
            )
            required_parameters(app.openapi_schema, routes)
            app.openapi_schema = security_requirements(app.openapi_schema, routes)
            app.openapi_schema = rate_limits(app.openapi_schema, routes, settings)
        return app.openapi_schema

    app.openapi = openapi
    # the URL of the setting only: FastAPI would add the root path of the
    # server before it
    app.root_path_in_servers = servers(settings) is None
    app.title = TITLE
    app.openapi_url = '/openapi.json'
    # FastAPI's own routes (get_swagger_ui_html, get_redoc_html): out of the
    # document, and the URL of the document under the root path of the
    # server. No OAuth2 redirection: the token is an `Authorization` header.
    app.docs_url = '/docs'
    app.redoc_url = '/redoc'
    app.swagger_ui_oauth2_redirect_url = None
    app.setup()
    for route in app.router.routes:
        if getattr(route, 'path', None) == app.openapi_url:
            route.app = _cached(route.app)


# the document changes only with a new version of the API: kept by the
# browsers and the proxies for a few minutes, as no cache is in front of the
# API (#2878)
CACHE_CONTROL = 'public, max-age=300'


def _cached(asgi_app):
    """Wrap the ASGI app of a route to answer with CACHE_CONTROL."""
    # Vary: Origin, also without an Origin: the CORS headers depend on it
    # (web.cors), and a copy kept for a request of the same origin must not
    # answer a cross-origin one

    async def app(scope, receive, send):
        async def send_cached(message):
            if message['type'] == 'http.response.start':
                headers = []
                vary = []
                for k, v in message.get('headers', []):
                    if k.lower() == b'vary':
                        vary += [x.strip() for x in v.split(b',') if x.strip()]
                    elif k.lower() != b'cache-control':
                        headers.append((k, v))
                if b'origin' not in (x.lower() for x in vary):
                    vary.append(b'Origin')
                headers.append((b'cache-control', CACHE_CONTROL.encode()))
                headers.append((b'vary', b', '.join(vary)))
                message = {**message, 'headers': headers}
            await send(message)

        await asgi_app(scope, receive, send_cached)

    return app
