"""Guard rails of /openapi.json while it is completed (#2878)."""

import re

from fastapi.routing import APIRoute
from openapi_spec_validator import OpenAPIV31SpecValidator
from pydantic import BaseModel
from starlette.convertors import IntegerConvertor

from c2corg_api.app import create_fastapi_app
from c2corg_api.tests.client import Client
from c2corg_api.web import responses
from c2corg_api.web.checks import REQUIRED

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
    # TEMPORARY (backfill of the partner outings): delete with the backfill_* files
    ('GET', '/partner-outings/backfill'),
}

# The operations whose 2xx answer has no schema (`application/json: {}`).
# Each phase 4 PR of #2878 lowers it, down to 0. 136: master's count when
# this guard landed (GET /documents/external-links/{id} came just before it).
# 132: - 4, batch 4a (GET /search, /documents/changes,
# /document/{id}/history/{lang}, /associations-history).
MAX_UNTYPED_RESPONSES = 132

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


class TestOpenApiSecurity:
    def test_security_scheme(self):
        # the token of POST /users/login, as web.auth parses it: Swagger UI's
        # "Authorize" sends the pasted value as the header
        schemes = _document(_app())['components']['securitySchemes']
        assert schemes['jwt']['type'] == 'apiKey'
        assert schemes['jwt']['in'] == 'header'
        assert schemes['jwt']['name'] == 'Authorization'
        assert 'JWT token="<token>"' in schemes['jwt']['description']
        assert '/users/login' in schemes['jwt']['description']

    def test_public_route(self):
        operation = _operations(_document(_app()))[('GET', '/areas/{id}')]
        assert 'security' not in operation
        assert 'x-required-role' not in operation
        assert not {'401', '403'} & set(operation['responses'])

    def test_user_route(self):
        operation = _operations(_document(_app()))[('GET', '/users/account')]
        assert operation['security'] == [{'jwt': []}]
        assert 'x-required-role' not in operation
        assert {'401', '403'} <= set(operation['responses'])

    def test_moderator_route(self):
        operations = _operations(_document(_app()))
        operation = operations[('GET', '/documents/deleted')]
        assert operation['security'] == [{'jwt': []}]
        assert operation['x-required-role'] == 'moderator'
        assert operation['description'].startswith('**Moderator only.**')
        for status in ('401', '403'):
            schema = operation['responses'][status]['content']['application/json']
            assert schema['schema'] == {'$ref': '#/components/schemas/Errors'}
        # a moderator write, with its body
        operation = operations[('POST', '/documents/protect')]
        assert operation['x-required-role'] == 'moderator'
        assert {'400', '401', '403', '422'} <= set(operation['responses'])

    def test_removal_route(self):
        # the account removals: authenticated for the route, a moderator of
        # the topoguide or of the forum for the view (views.user_removal)
        operations = _operations(_document(_app()))
        for key in (
            ('GET', '/users/removals'),
            ('GET', '/users/removals/count'),
            ('POST', '/users/removals'),
            ('PUT', '/users/removals/{id}'),
            ('POST', '/users/removals/{id}/validate'),
            ('POST', '/users/removals/{id}/unvalidate'),
            ('POST', '/users/removals/{id}/cancel'),
        ):
            operation = operations[key]
            assert operation['security'] == [{'jwt': []}], key
            assert operation['x-required-role'] == 'moderator', key
            assert 'of the forum' in operation['description'], key
            assert 'forum' in operation['responses']['403']['description'], key

    def test_security_follows_the_permission(self):
        # every operation as its endpoint's `permission` (routes.txt): none
        # for a public route, the token for the others; the role from
        # `required_role` when the view checks it, else from the permission
        app = _app()
        operations = _operations(_document(app))
        for route in app.router.routes:
            if not isinstance(route, APIRoute) or not route.include_in_schema:
                continue
            permission = getattr(route.endpoint, 'permission', None)
            required_role = getattr(route.endpoint, 'required_role', None)
            if required_role:
                assert permission == 'authenticated', route.path_format
            moderator = permission == 'moderator' or bool(required_role)
            for method in route.methods - {'HEAD'}:
                operation = operations.get((method, route.path_format))
                if operation is None:
                    continue
                assert bool(operation.get('security')) == bool(permission), (
                    method,
                    route.path_format,
                )
                assert operation.get('x-required-role') == (
                    'moderator' if moderator else None
                ), (method, route.path_format)


def _sample_path(route):
    """Return a path of the route, its parameters filled with valid values."""
    # an int where the route wants one (`{id:int}`), else a language: enough
    # for the request to reach the route, whose permission is checked first
    path = route.path_format
    for name, convertor in route.param_convertors.items():
        value = '1' if isinstance(convertor, IntegerConvertor) else 'fr'
        path = path.replace(f'{{{name}}}', value)
    return path


def _refused_anonymous(response):
    """Whether the answer is the 403 of a permission check (web.checks)."""
    if response.status_code != 403:
        return False
    errors = response.json().get('errors', [])
    return any(error.get('description') in REQUIRED.values() for error in errors)


class TestOpenApiPermissionGuard:
    # `permission` is the metadata the document (and routes.txt) is built
    # from; the checks themselves are the routes' own (web.checks,
    # serve_read, include_handler_write). These keep both in step.

    def _anonymous_answers(self, select):
        # requests without a token: the 403 of a permission check comes
        # before the parameters, the body and the database are read
        app = _app()
        client = Client(app)
        for route in app.router.routes:
            if not isinstance(route, APIRoute) or not route.include_in_schema:
                continue
            permission = getattr(route.endpoint, 'permission', None)
            for method in sorted(route.methods - {'HEAD'}):
                if not select(method, permission):
                    continue
                response = client._client.request(
                    method,
                    _sample_path(route),
                    headers={'Content-Type': 'application/json'},
                    content=None if method == 'GET' else '{}',
                )
                yield method, route.path_format, permission, response

    def test_protected_routes_refuse_anonymous_users(self):
        # a route described as protected refuses a request without a token
        answers = list(self._anonymous_answers(lambda method, perm: perm))
        assert answers
        for method, path, permission, response in answers:
            assert _refused_anonymous(response), (method, path, response.status_code)
            assert REQUIRED[permission] in response.text, (method, path)

    def test_public_reads_accept_anonymous_users(self):
        # the other way round, for the reads (a GET changes nothing, it can
        # be sent to any route): a GET refusing anonymous users needs a
        # `permission`, so that it is described as protected. The writes get
        # theirs from the checks of their function (include_handler_write).
        # The routes open to anonymous users that answer more to a user
        # (e.g. /profiles/{id}, /profile-feed, /search, masked versions) stay
        # public: docs/openapi.md lists them.
        answers = list(
            self._anonymous_answers(lambda method, perm: method == 'GET' and not perm)
        )
        assert answers
        for method, path, _, response in answers:
            assert response.status_code != 403, (method, path, response.text)


def _schema_of_200(operation):
    return operation['responses']['200']['content']['application/json']['schema']


class TestOpenApiResponses:
    # the response schemas come from the models of web.responses

    def test_response_schemas_are_models(self):
        # `response_schema` names a model, not a component by its name
        app = _app()
        for route in app.router.routes:
            schema = getattr(getattr(route, 'endpoint', None), 'response_schema', None)
            if schema is not None:
                assert isinstance(schema, type), route.path_format
                assert issubclass(schema, BaseModel), route.path_format

    def test_component_names(self):
        # a schema is named after its class: two models of the same name
        # would get a module-qualified name from pydantic
        models = [
            route.endpoint.response_schema
            for route in _app().router.routes
            if getattr(getattr(route, 'endpoint', None), 'response_schema', None)
        ]
        _, schemas = responses.components(models)
        assert all(re.fullmatch(r'[A-Za-z][A-Za-z0-9]*', name) for name in schemas)
        # the inline models are written where they are used
        assert not {'PartnerCredit', 'UiPreference', 'ChangeAuthor'} & set(schemas)
        # and they are all in the document
        document_schemas = _document(_app())['components']['schemas']
        assert set(schemas) <= set(document_schemas)

    def test_conventions(self):
        schemas = _document(_app())['components']['schemas']
        # optional fields: not required, without a default
        changes = schemas['DocumentChanges']
        assert changes['required'] == ['feed']
        assert 'default' not in changes['properties']['pagination_token']
        # `X | None`: a type and null
        version = schemas['VersionInfo']['properties']
        assert version['comment']['type'] == ['string', 'null']
        assert version['written_at'] == {'type': 'string', 'format': 'date-time'}
        archive = schemas['LinkArchive']['properties']['review']
        assert archive['enum'] == ['validated', 'refused', None]
        # an inline model, and the description of the field
        user = schemas['AssociationChange']['properties']['user']
        assert user['type'] == 'object'
        assert user['description'] == 'Who changed it.'
        assert 'title' not in user
        assert 'title' not in user['properties']['user_id']

    def test_batch_4a(self):
        # #2878, phase 4: search and the histories
        operations = _operations(_document(_app()))
        for key, component in {
            ('GET', '/search'): 'SearchResults',
            ('GET', '/documents/changes'): 'DocumentChanges',
            ('GET', '/document/{id}/history/{lang}'): 'DocumentHistory',
            ('GET', '/associations-history'): 'AssociationsHistory',
        }.items():
            assert _schema_of_200(operations[key]) == {
                '$ref': f'#/components/schemas/{component}'
            }, key
