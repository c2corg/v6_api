"""Guard rails of /openapi.json while it is completed (#2878)."""

from fastapi.routing import APIRoute
from openapi_spec_validator import OpenAPIV31SpecValidator

from c2corg_api.app import create_fastapi_app
from c2corg_api.tests.client import Client

# The routes not in the document yet: writes without a body schema, which
# `include_handler_write` (web.documents) does not mark `described`. The list
# may only shrink: phase 3 of #2878 empties it.
KNOWN_UNDESCRIBED = {
    ('POST', '/routes/update_public_transportation_rating'),
    ('POST', '/cooker'),
    ('POST', '/getpolygoncoverage'),
    ('POST', '/users/validate_register_email/{nonce}'),
    ('POST', '/users/request_password_change'),
    ('POST', '/users/validate_new_password/{nonce}'),
    ('POST', '/users/validate_change_email/{nonce}'),
    ('POST', '/users/renew'),
    ('POST', '/users/logout'),
    ('POST', '/users/mailinglists'),
    ('DELETE', '/favourites/folders/{id}'),
    ('DELETE', '/documents/delete/{id}'),
    ('DELETE', '/documents/delete/{id}/{lang}'),
    ('POST', '/documents/deleted/{id}/restore'),
    ('POST', '/documents/merged/{id}/unmerge'),
}

# The operations whose 2xx answer has no schema (`application/json: {}`).
# Each phase 4 PR of #2878 lowers it, down to 0. 136: master's count when
# this guard landed (GET /documents/external-links/{id} came just before it).
MAX_UNTYPED_RESPONSES = 136

_METHODS = {'get', 'put', 'post', 'delete', 'patch', 'options', 'head', 'trace'}


def _app():
    return create_fastapi_app({'api.openapi': 'true'})


def _document(app):
    return Client(app).get('/openapi.json').json


def _operations(document):
    """Return the operations of the document, by (method, path)."""
    return {
        (method.upper(), path): operation
        for path, item in document['paths'].items()
        for method, operation in item.items()
        if method in _METHODS
    }


def _routes(app):
    """Return the (method, path) of the routes of the app."""
    # HEAD answers as GET does: described once (web.openapi). The routes out
    # of the schema (`include_in_schema=False`, e.g. /docs) are not API routes.
    return {
        (method, route.path_format)
        for route in app.router.routes
        if isinstance(route, APIRoute) and route.include_in_schema
        for method in route.methods - {'HEAD'}
    }


def _typed(operation):
    """Whether a 2xx answer of the operation has a schema."""
    return any(
        status.startswith('2') and media.get('schema')
        for status, response in operation['responses'].items()
        for media in response.get('content', {}).values()
    )


class TestOpenApiRoutes:
    def test_every_route_is_described(self):
        app = _app()
        routes = _routes(app)
        operations = set(_operations(_document(app)))
        missing = routes - operations - KNOWN_UNDESCRIBED
        assert missing == set(), (
            'routes missing from /openapi.json: mark their endpoint `described`'
        )
        # nothing in the document that is not a route
        assert operations <= routes

    def test_known_undescribed_only_shrinks(self):
        app = _app()
        operations = set(_operations(_document(app)))
        described = KNOWN_UNDESCRIBED & operations
        assert described == set(), (
            'these routes are described now: remove them from KNOWN_UNDESCRIBED'
        )
        # and the list names routes of the app
        assert KNOWN_UNDESCRIBED <= _routes(app)


class TestOpenApiDocument:
    def test_valid_openapi_3_1(self):
        document = _document(_app())
        assert document['openapi'].startswith('3.1.')
        errors = [
            f'{"/".join(map(str, error.path))}: {error.message}'
            for error in OpenAPIV31SpecValidator(document).iter_errors()
        ]
        assert errors == []

    def test_untyped_responses(self):
        # a ratchet: the count may not grow, and the threshold follows it down
        operations = _operations(_document(_app()))
        untyped = [key for key, op in operations.items() if not _typed(op)]
        assert len(untyped) <= MAX_UNTYPED_RESPONSES, (
            f'{len(untyped)} operations without a 2xx response schema, more than '
            f'MAX_UNTYPED_RESPONSES ({MAX_UNTYPED_RESPONSES}): describe the '
            'answer of the new routes (`response_schema`)'
        )
        assert len(untyped) == MAX_UNTYPED_RESPONSES, (
            f'only {len(untyped)} operations without a 2xx response schema now: '
            f'lower MAX_UNTYPED_RESPONSES to {len(untyped)}'
        )
