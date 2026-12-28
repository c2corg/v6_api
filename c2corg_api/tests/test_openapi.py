"""Guard rails of /openapi.json while it is completed (#2878)."""

import ast
import json
import re
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.routing import APIRoute
from openapi_spec_validator import OpenAPIV31SpecValidator
from pydantic import BaseModel
from starlette.convertors import IntegerConvertor

import c2corg_api
from c2corg_api.app import create_fastapi_app
from c2corg_api.httpexceptions import HTTPServiceUnavailable
from c2corg_api.scripts import export_openapi
from c2corg_api.security import rate_limiting
from c2corg_api.tests import configfile as test_configfile
from c2corg_api.tests import settings
from c2corg_api.tests.client import Client
from c2corg_api.transport import network
from c2corg_api.views.navitia import configure_jobs_redis
from c2corg_api.web import openapi_tags, responses
from c2corg_api.web.checks import REQUIRED

# The operations whose 2xx answer has no schema (`application/json: {}`).
# Each phase 4 PR of #2878 lowers it, down to 0. 136: master's count when
# this guard landed (GET /documents/external-links/{id} came just before it).
# 151: + 15, the write routes without a body schema described by phase 3
# (logout, the deletions...), whose answers phase 4 describes.
# 147: - 4, batch 4a (GET /search, /documents/changes,
# /document/{id}/history/{lang}, /associations-history).
# 102: - 16, batch 4c (the feeds, the favourites), - 29, batch 4b (the
# users).
# 82: - 20, batch 4e (the stop areas, the public transport searches and
# coverages, the avalanche bulletins; not the progress streams of the
# Navitia jobs, server-sent events, nor the PDF bulletin).
# 66: - 16, batch 4g (the health check, the map overlays, the sitemaps, the
# Markdown renderer, and the answers that are not JSON: the XML sitemaps, the
# PDF bulletin, the breached passwords, the progress streams, the redirect of
# the image proxy).
# 38: - 28, batch 4f (the document actions and the moderation routes).
# 0: - 38, batch 4d (the document writes and their info, the associations,
# the follows and blocks, the forum topics).
MAX_UNTYPED_RESPONSES = 0

# The routes left out of the document: only the temporary backfill of the
# partner outings (c2corg/v6_api#2763), deleted with the backfill_* files
NOT_DESCRIBED = {('GET', '/partner-outings/backfill')}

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
    """Whether the answer of the operation is described.

    A 2xx answer with a schema (JSON or another media type), or, for an
    operation that only redirects (no 2xx), a 3xx telling where (`Location`).
    """
    responses = operation['responses']
    if any(
        status.startswith('2') and media.get('schema')
        for status, response in responses.items()
        for media in response.get('content', {}).values()
    ):
        return True
    return not any(status.startswith('2') for status in responses) and any(
        status.startswith('3') and 'Location' in response.get('headers', {})
        for status, response in responses.items()
    )


class TestOpenApiRoutes:
    def test_every_route_is_described(self):
        app = _app()
        routes = _routes(app)
        operations = set(_operations(_document(app)))
        # the write routes are all described since phase 3 of #2878, with or
        # without a body (include_handler_write)
        missing = routes - operations - NOT_DESCRIBED
        assert missing == set(), (
            'routes missing from /openapi.json: mark their endpoint `described`'
        )
        # nothing in the document that is not a route
        assert operations <= routes


# The write routes phase 3 of #2878 described: (method, path) -> path
# parameters, the component of their body (None: no body), the role they
# require (None: public)
WRITES_OF_PHASE_3 = {
    ('POST', '/routes/update_public_transportation_rating'): ([], None, 'moderator'),
    ('POST', '/cooker'): ([], 'Markdowns', None),
    ('POST', '/getpolygoncoverage'): ([], 'PolygonCoverage', None),
    ('POST', '/users/validate_register_email/{nonce}'): (['nonce'], None, None),
    ('POST', '/users/request_password_change'): ([], 'PasswordChangeRequest', None),
    ('POST', '/users/validate_new_password/{nonce}'): (['nonce'], 'NewPassword', None),
    ('POST', '/users/validate_change_email/{nonce}'): (['nonce'], None, None),
    ('POST', '/users/renew'): ([], None, 'authenticated'),
    ('POST', '/users/logout'): ([], None, 'authenticated'),
    ('DELETE', '/favourites/folders/{id}'): (['id'], None, 'authenticated'),
    ('DELETE', '/documents/delete/{id}'): (['id'], None, 'authenticated'),
    ('DELETE', '/documents/delete/{id}/{lang}'): (['id', 'lang'], None, 'moderator'),
    ('POST', '/documents/deleted/{id}/restore'): (['id'], None, 'moderator'),
    ('POST', '/documents/merged/{id}/unmerge'): (['id'], None, 'moderator'),
}


class TestOpenApiWriteRoutes:
    def test_writes_of_phase_3(self):
        operations = _operations(_document(_app()))
        for key, (parameters, body, role) in WRITES_OF_PHASE_3.items():
            operation = operations[key]
            # the path parameters, read by the view: an integer id
            path_parameters = {
                p['name']: p
                for p in operation.get('parameters', [])
                if p['in'] == 'path'
            }
            assert sorted(path_parameters) == sorted(parameters), key
            for name, parameter in path_parameters.items():
                assert parameter['required'] is True, key
                expected = 'integer' if name == 'id' else 'string'
                assert parameter['schema']['type'] == expected, key
            # the body, if the route reads one
            responses = operation['responses']
            if body is None:
                assert 'requestBody' not in operation, key
                assert '422' not in responses, key
            else:
                content = operation['requestBody']['content']['application/json']
                assert content['schema'] == {'$ref': f'#/components/schemas/{body}'}
                assert '422' in responses, key
            # the refusals of the checks (Origin, validators, view)
            assert '400' in responses, key
            # the security, from the permission of the route
            if role is None:
                assert 'security' not in operation, key
            else:
                assert operation['security'] == [{'jwt': []}], key
                assert operation.get('x-required-role') == (
                    'moderator' if role == 'moderator' else None
                ), key

    def test_documented_bodies(self):
        # the bodies the views check themselves (`@write(body=...)`): as
        # their validators accept them
        schemas = _document(_app())['components']['schemas']
        email = schemas['PasswordChangeRequest']
        assert email['required'] == ['email']
        assert email['properties']['email']['type'] == 'string'
        password = schemas['NewPassword']
        assert password['required'] == ['password']
        assert password['properties']['password']['minLength'] == 12
        polygon = schemas['PolygonCoverage']
        assert polygon['required'] == ['geom_detail']
        assert polygon['properties']['geom_detail']['type'] == 'string'
        markdowns = schemas['Markdowns']
        assert markdowns['type'] == 'object'
        assert markdowns['additionalProperties'] is True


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


# The summary of an operation (docs/openapi.md): what it does for the client,
# in one line of SUMMARY_MAX_LENGTH characters at most, in the imperative,
# without a final period: "Create a route". Its first word is one of these
# verbs: add a verb here when a new summary needs one.
SUMMARY_MAX_LENGTH = 60
SUMMARY_VERBS = {
    'Add',
    'Apply',
    'Associate',
    'Block',
    'Cancel',
    'Change',
    'Check',
    'Confirm',
    'Count',
    'Create',
    'Decide',
    'Delete',
    'Dismiss',
    'Follow',
    'Get',
    'List',
    'Log',
    'Mask',
    'Merge',
    'Move',
    'Open',
    'Order',
    'Protect',
    'Recompute',
    'Redirect',
    'Remove',
    'Rename',
    'Render',
    'Renew',
    'Replace',
    'Request',
    'Restore',
    'Revert',
    'Review',
    'Rewrite',
    'Rotate',
    'Search',
    'Send',
    'Set',
    'Start',
    'Suggest',
    'Tell',
    'Trust',
    'Unblock',
    'Undo',
    'Unfollow',
    'Unmask',
    'Update',
    'Validate',
}
# the most operations a tag holds: a family a reader can scan
MAX_OPERATIONS_PER_TAG = 25


class TestOpenApiSummariesAndTags:
    def test_summaries(self):
        # FastAPI's default summary is the name of the endpoint, title-cased:
        # `Endpoint` for every write (include_handler_write)
        operations = _operations(_document(_app()))
        for key, operation in operations.items():
            summary = operation.get('summary', '')
            assert summary and summary != 'Endpoint', key
            assert summary == summary.strip() and '\n' not in summary, key
            assert len(summary) <= SUMMARY_MAX_LENGTH, (key, summary)
            assert not summary.endswith(('.', ':', ';')), (key, summary)
            assert summary.split()[0] in SUMMARY_VERBS, (key, summary)

    def test_summaries_are_unique(self):
        # each says what its operation does, not what a family of them does
        operations = _operations(_document(_app()))
        summaries = {}
        for key, operation in operations.items():
            summaries.setdefault(operation['summary'], []).append(key)
        assert {s: keys for s, keys in summaries.items() if len(keys) > 1} == {}

    def test_document_types_are_named(self):
        # the routes of each document type (web.documents) name it
        operations = _operations(_document(_app()))
        assert operations[('GET', '/routes')]['summary'] == 'List or search the routes'
        assert operations[('POST', '/routes')]['summary'] == 'Create a route'
        assert operations[('PUT', '/xreports/{id}')]['summary'] == (
            'Update an incident report'
        )
        assert operations[('GET', '/images/{id}/{lang}/{version_id}')]['summary'] == (
            'Get a version of an image'
        )

    def test_tags_are_declared(self):
        # every tag used is declared, with a description, in the order of
        # web.openapi_tags.TAGS; none is declared unused
        document = _document(_app())
        declared = [tag['name'] for tag in document['tags']]
        assert declared == [tag['name'] for tag in openapi_tags.TAGS]
        assert len(set(declared)) == len(declared)
        for tag in document['tags']:
            description = tag.get('description', '')
            assert description.endswith('.') and '\n' not in description, tag
        used = {}
        for key, operation in _operations(document).items():
            # one family per operation
            assert len(operation.get('tags', [])) == 1, key
            used.setdefault(operation['tags'][0], []).append(key)
        assert set(used) == set(declared)
        assert {
            tag: len(keys)
            for tag, keys in used.items()
            if len(keys) > MAX_OPERATIONS_PER_TAG
        } == {}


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

    def test_batch_4e(self):
        # #2878, phase 4: public transports and avalanche bulletins
        operations = _operations(_document(_app()))
        result = 'NavitiaJobResult'
        for key, component in {
            ('GET', '/stopareas'): 'Stopareas',
            ('GET', '/stopareas/{id}'): 'Stoparea',
            ('GET', '/stopareas/{id}/{lang}/info'): 'StopareaInfo',
            ('GET', '/waypoints_stopareas/{id}/{lang}/info'): 'WaypointStopareaInfo',
            ('GET', '/waypoints/{waypoint_id}/stopareas'): 'WaypointStopareas',
            ('GET', '/waypoints/{waypoint_id}/isReachable'): 'WaypointReachability',
            ('GET', '/reachableroutes'): 'Documents',
            ('GET', '/reachablewaypoints'): 'Documents',
            ('GET', '/navitia/journeys'): 'NavitiaJourneys',
            ('GET', '/navitia/isochronesreachableroutes'): 'IsochroneDocuments',
            ('GET', '/navitia/isochronesreachablewaypoints'): 'IsochroneDocuments',
            ('GET', '/navitia/journeyreachableroutes/start'): 'NavitiaJob',
            ('GET', '/navitia/journeyreachablewaypoints/start'): 'NavitiaJob',
            ('GET', '/navitia/journeyreachableroutes/result/{job_id}'): result,
            ('GET', '/navitia/journeyreachablewaypoints/result/{job_id}'): result,
            ('GET', '/getcoverage'): 'Coverage',
            ('POST', '/getpolygoncoverage'): 'Coverages',
            ('GET', '/avalanche/bulletins'): 'AvalancheBulletins',
            ('GET', '/avalanche/days'): 'AvalancheDays',
            ('GET', '/avalanche/regions'): 'AvalancheRegions',
            ('GET', '/avalanche/regions/polygons'): 'AvalancheRegionPolygons',
            ('GET', '/airspaces'): 'Airspaces',
        }.items():
            assert _schema_of_200(operations[key]) == {
                '$ref': f'#/components/schemas/{component}'
            }, key
        # the parameter the route answers 400 without, though `region: str |
        # None` lets it answer in the error envelope
        parameters = operations[('GET', '/avalanche/bulletins')]['parameters']
        assert [p['name'] for p in parameters if p.get('required')] == ['region']
        # a pass-through answer of Navitia is left open
        schemas = _document(_app())['components']['schemas']
        assert schemas['NavitiaJourneys']['additionalProperties'] is True
        assert schemas['NavitiaJourneys']['description'] == (
            'The answer of the journeys of Navitia, as it is: see '
            '[its documentation](https://doc.navitia.io/#journeys).'
        )

    def test_batch_4b(self):
        # #2878, phase 4: the users
        operations = _operations(_document(_app()))
        for key, component in {
            ('GET', '/users/account'): 'Account',
            ('POST', '/users/account'): 'AccountChanges',
            ('GET', '/users/blocked'): 'BlockedUsers',
            ('GET', '/users/blocked/{id}'): 'IsBlocked',
            ('POST', '/users/discourse-redirect'): 'DiscourseRedirect',
            ('GET', '/users/following'): 'FollowedUsers',
            ('GET', '/users/following-user/{id}'): 'IsFollowing',
            ('POST', '/users/login'): 'Login',
            ('POST', '/users/logout'): 'Logout',
            ('GET', '/users/partners'): 'Partners',
            ('GET', '/users/preferences'): 'FeedPreferences',
            ('POST', '/users/preferences'): 'Empty',
            ('POST', '/users/register'): 'NewAccount',
            ('GET', '/users/removals'): 'RemovalRequests',
            ('POST', '/users/removals'): 'RemovalRequest',
            ('GET', '/users/removals/count'): 'RemovalRequestsCount',
            ('PUT', '/users/removals/{id}'): 'RemovalRequest',
            ('POST', '/users/removals/{id}/cancel'): 'RemovalRequest',
            ('POST', '/users/removals/{id}/unvalidate'): 'RemovalRequest',
            ('POST', '/users/removals/{id}/validate'): 'RemovalRequest',
            ('POST', '/users/renew'): 'Login',
            ('POST', '/users/request_password_change'): 'Empty',
            ('GET', '/users/token'): 'TokenInfo',
            ('POST', '/users/update_preferred_language'): 'Empty',
            ('POST', '/users/validate_change_email/{nonce}'): 'Null',
            ('POST', '/users/validate_new_password/{nonce}'): 'Empty',
            ('POST', '/users/validate_register_email/{nonce}'): 'Login',
        }.items():
            assert _schema_of_200(operations[key]) == {
                '$ref': f'#/components/schemas/{component}'
            }, key
        schemas = _document(_app())['components']['schemas']
        assert schemas['Null']['type'] == 'null'
        assert schemas['Empty']['additionalProperties'] is False

    def test_batch_4c(self):
        # #2878, phase 4: the feeds, the favourites and their former routes
        operations = _operations(_document(_app()))
        for key, component in {
            ('GET', '/feed'): 'Feed',
            ('GET', '/personal-feed'): 'Feed',
            ('GET', '/profile-feed'): 'Feed',
            ('GET', '/favourites'): 'Favourites',
            ('POST', '/favourites/add'): 'Empty',
            ('GET', '/favourites/folders'): 'FavouriteFolders',
            ('POST', '/favourites/folders'): 'FavouriteFolder',
            ('POST', '/favourites/folders/order'): 'FavouriteFolders',
            ('DELETE', '/favourites/folders/{id}'): 'Empty',
            ('PUT', '/favourites/folders/{id}'): 'FavouriteFolder',
            ('GET', '/favourites/has/{document_id}'): 'FavouriteState',
            ('POST', '/favourites/move'): 'Empty',
            ('POST', '/favourites/remove'): 'Empty',
            ('POST', '/tags/add'): 'Empty',
            ('GET', '/tags/has/{document_id}'): 'TodoTag',
            ('POST', '/tags/remove'): 'Empty',
        }.items():
            assert _schema_of_200(operations[key]) == {
                '$ref': f'#/components/schemas/{component}'
            }, key

    def test_batch_4d(self):
        # #2878, phase 4: the document writes, their info, the associations,
        # the follows and blocks, the forum topics
        operations = _operations(_document(_app()))
        expected = {
            ('POST', '/images/list'): 'ImagesCreated',
            ('POST', '/associations'): 'Empty',
            ('DELETE', '/associations'): 'Empty',
            ('POST', '/users/follow'): 'Empty',
            ('POST', '/users/unfollow'): 'Empty',
            ('POST', '/users/block'): 'Empty',
            ('POST', '/users/unblock'): 'Empty',
            ('POST', '/forum/topics'): 'ForumTopic',
            ('POST', '/routes/update_public_transportation_rating'): 'Null',
        }
        prefixes = (
            'areas',
            'articles',
            'books',
            'images',
            'maps',
            'outings',
            'profiles',
            'routes',
            'waypoints',
            'xreports',
        )
        for prefix in prefixes:
            if prefix != 'profiles':
                expected[('POST', f'/{prefix}')] = 'DocumentCreated'
            expected[('PUT', f'/{prefix}/{{id}}')] = 'Empty'
            expected[('GET', f'/{prefix}/{{id}}/{{lang}}/info')] = 'DocumentInfo'
        assert len(expected) == 38
        for key, component in expected.items():
            assert _schema_of_200(operations[key]) == {
                '$ref': f'#/components/schemas/{component}'
            }, key
        schemas = _document(_app())['components']['schemas']
        # the answer of Discourse, passed through
        assert schemas['ForumTopic']['additionalProperties'] is True
        # the two shapes of the info: a locale, or the redirection
        info = schemas['DocumentInfo']
        assert 'required' not in info
        assert set(info['properties']) == {
            'document_id',
            'locales',
            'redirects_to',
            'available_langs',
        }
        # the types with a preview: the fields of a listing, and the image
        for prefix in (
            'articles',
            'books',
            'images',
            'outings',
            'routes',
            'waypoints',
        ):
            key = ('GET', f'/{prefix}/{{id}}/{{lang}}/preview')
            assert _schema_of_200(operations[key]) == {
                '$ref': '#/components/schemas/DocumentPreview'
            }
        preview = schemas['DocumentPreview']
        assert preview['additionalProperties'] is True
        assert preview['properties']['image']['type'] == ['object', 'null']
        title_prefix = info['properties']['locales']['items']['properties'][
            'title_prefix'
        ]
        assert title_prefix['type'] == ['string', 'null']

    def test_batch_4f(self):
        # #2878, phase 4: the document actions and the moderation routes
        operations = _operations(_document(_app()))
        for key, component in {
            ('GET', '/documents/broken-links'): 'BrokenLinks',
            ('DELETE', '/documents/delete/{id}'): 'Empty',
            ('GET', '/documents/delete/{id}/images'): 'DeletionImages',
            ('DELETE', '/documents/delete/{id}/{lang}'): 'Empty',
            ('GET', '/documents/deleted'): 'DeletedDocuments',
            ('GET', '/documents/deleted/{id}'): 'DeletedDocument',
            ('POST', '/documents/deleted/{id}/restore'): 'Restored',
            ('GET', '/documents/external-links'): 'ExternalLinks',
            ('POST', '/documents/external-links/recheck'): 'LinkRecheck',
            ('POST', '/documents/external-links/replace'): 'LinkReplaced',
            ('POST', '/documents/external-links/review'): 'LinkReview',
            ('POST', '/documents/external-links/review-host'): 'HostReview',
            ('GET', '/documents/external-links/{id}'): 'DocumentExternalLinks',
            ('GET', '/documents/link/{id}'): 'DocumentLink',
            ('POST', '/documents/merge'): 'Empty',
            ('POST', '/documents/merged/{id}/unmerge'): 'Unmerged',
            ('POST', '/documents/protect'): 'Empty',
            ('POST', '/documents/unprotect'): 'Empty',
            ('POST', '/documents/revert'): 'Empty',
            ('GET', '/documents/access-suggestions'): 'AccessSuggestions',
            ('GET', '/documents/missing-access'): 'MissingAccesses',
            ('POST', '/documents/missing-access/dismiss'): 'Empty',
            ('POST', '/documents/missing-access/restore'): 'Empty',
            ('GET', '/documents/site-addresses'): 'SiteAddresses',
            ('POST', '/documents/site-addresses/rewrite'): 'SiteAddressesRewritten',
            ('GET', '/images/broken-embeds'): 'BrokenEmbeds',
            ('GET', '/images/duplicates'): 'DuplicateImages',
            ('POST', '/images/duplicates/dismiss'): 'DismissedDuplicates',
            ('GET', '/images/orphans'): 'OrphanImages',
            ('POST', '/images/rotate'): 'RotatedImage',
            ('POST', '/versions/mask'): 'Empty',
            ('POST', '/versions/unmask'): 'Empty',
        }.items():
            assert _schema_of_200(operations[key]) == {
                '$ref': f'#/components/schemas/{component}'
            }, key
        # the deletions and the merges in one list, told apart by `kind`
        schemas = _document(_app())['components']['schemas']
        item = schemas['DeletedDocuments']['properties']['documents']['items']
        assert item['discriminator']['propertyName'] == 'kind'
        assert item['discriminator']['mapping'] == {
            'deleted': '#/components/schemas/DeletedDocumentSummary',
            'merged': '#/components/schemas/MergedDocumentSummary',
        }
        # a user removed since: only the id
        user = schemas['DeletedDocument']['properties']['contributors']['items']
        assert user['properties']['name']['type'] == ['string', 'null']

    def test_batch_4g(self):
        # #2878, phase 4: the health check, the maps, the sitemaps, the cooker
        operations = _operations(_document(_app()))
        for key, component in {
            ('GET', '/health'): 'Health',
            ('POST', '/cooker'): 'CookedMarkdowns',
            ('GET', '/outings/map/heatmap'): 'Heatmap',
            ('GET', '/routes/map/heatmap'): 'Heatmap',
            ('GET', '/outings/map/tracks'): 'MapTracks',
            ('GET', '/routes/map/tracks'): 'MapTracks',
            ('GET', '/waypoints/map/peaks'): 'Peaks',
            ('GET', '/sitemaps'): 'Sitemaps',
            ('GET', '/sitemaps/{doc_type}/{i}'): 'Sitemap',
        }.items():
            assert _schema_of_200(operations[key]) == {
                '$ref': f'#/components/schemas/{component}'
            }, key
        # the health check answers the same with a 500 and a 404
        health = operations[('GET', '/health')]['responses']
        for status in ('404', '500'):
            assert health[status]['content']['application/json']['schema'] == {
                '$ref': '#/components/schemas/Health'
            }

    def test_batch_4g_not_json(self):
        # #2878, phase 4: the answers that are not JSON, in their media type
        # (web.responses.RawAnswer), not `application/json`
        operations = _operations(_document(_app()))
        progress = 'text/event-stream'
        for key, (media_type, schema) in {
            ('GET', '/sitemaps.xml'): ('text/xml', {'type': 'string'}),
            ('GET', '/sitemaps.xml/{doc_type}/{i}.xml'): (
                'text/xml',
                {'type': 'string'},
            ),
            ('GET', '/avalanche/bulletins/{region_id}/pdf'): (
                'application/pdf',
                {'type': 'string', 'format': 'binary'},
            ),
            ('GET', '/users/pwned_range/{prefix}'): ('text/plain', None),
            ('GET', '/navitia/journeyreachableroutes/progress/{job_id}'): (
                progress,
                None,
            ),
            ('GET', '/navitia/journeyreachablewaypoints/progress/{job_id}'): (
                progress,
                None,
            ),
        }.items():
            operation = operations[key]
            assert _typed(operation), key
            content = operation['responses']['200']['content']
            assert list(content) == [media_type], key
            assert content[media_type]['schema']['type'] == 'string', key
            if schema is not None:
                assert content[media_type]['schema'] == schema, key
        # the image proxy redirects: no 200
        proxy = operations[('GET', '/images/proxy/{id}')]
        assert _typed(proxy)
        assert '200' not in proxy['responses']
        assert 'content' not in proxy['responses']['302']
        assert 'Location' in proxy['responses']['302']['headers']
        # a JSON 200 with an empty schema is not typed, nor a redirect next to it
        assert not _typed({'responses': {'200': {'content': {'application/json': {}}}}})
        redirect = {'headers': {'Location': {}}}
        assert not _typed({'responses': {'200': {}, '302': redirect}})


# the functions of security.rate_limiting that count a request: whoever calls
# one must be marked with its buckets (`rate_limited`), so that the document
# declares the 429. rate_limit_error is called by serve_write only, whose
# routes include_handler_write marks (write_rate_limits).
_LIMITERS = {
    'reserve_login_attempt',
    'account_recovery_limited',
    'navitia_rate_limited',
    'pwned_range_limited',
    'client_rate_limited',
    'favourites_rate_limited',
    'user_rate_limited',
    '_check_anonymous_rate_limit',
    'rate_limit_error',
}
_MARKED_ELSEWHERE = {
    ('c2corg_api/web/handlers.py', '_serve_write'),
    # counts for the two endpoints of the module, marked
    ('c2corg_api/web/transport.py', 'counted'),
}
_NAVITIA_PARAMETERS = {
    'from': '5.0;45.0',
    'to': '5.1;45.1',
    'datetime': '20260116T115100',
    'datetime_represents': 'departure',
    'boundary_duration': '3600',
    'walking_speed': '1.12',
    'max_walking_duration_to_pt': '1200',
}


def _limiter_callers():
    """Yield (file, function, marked) for the functions calling a limiter."""
    root = Path(c2corg_api.__file__).parent
    for path in sorted(root.rglob('*.py')):
        relative = path.relative_to(root.parent).as_posix()
        if relative.startswith('c2corg_api/tests/') or relative.endswith(
            'security/rate_limiting.py'
        ):
            continue
        tree = ast.parse(path.read_text())
        yield from _callers(relative, tree, marked=False)


def _callers(relative, node, marked):
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            child_marked = marked or any(
                isinstance(d, ast.Call) and getattr(d.func, 'id', '') == 'rate_limited'
                for d in child.decorator_list
            )
            calls = {
                n.func.id if isinstance(n.func, ast.Name) else n.func.attr
                for n in _own_nodes(child)
                if isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name | ast.Attribute)
            }
            if calls & _LIMITERS:
                yield relative, child.name, child_marked
            yield from _callers(relative, child, child_marked)
        else:
            yield from _callers(relative, child, marked)


def _own_nodes(function):
    """Yield the nodes of a function, not those of the functions it defines."""
    for child in ast.iter_child_nodes(function):
        if not isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            yield child
            yield from _own_nodes(child)


class TestOpenApiRateLimits:
    def test_every_write_is_rate_limited(self):
        # serve_write counts every write in the quota of its token's account
        # (or of its favourites, or of the link suggestions of the editor): a
        # 429 on each, with its bucket
        operations = _operations(_document(_app()))
        writes = {k: op for k, op in operations.items() if k[0] != 'GET'}
        assert writes
        for key, operation in writes.items():
            assert operation['responses']['429'] == {
                '$ref': '#/components/responses/TooManyRequests'
            }, key
            buckets = [limit['bucket'] for limit in operation['x-rate-limit']]
            if key[1].startswith(('/favourites/', '/tags/')):
                expected = 'favourites'
            elif key[1] == '/documents/link-suggestions/match':
                expected = 'link_suggestions_match'
            else:
                expected = 'write'
            assert buckets[-1] == expected, key

    def test_sensitive_routes(self):
        app = _app()
        operations = _operations(_document(app))
        buckets = {
            key: [limit['bucket'] for limit in op['x-rate-limit']]
            for key, op in operations.items()
            if 'x-rate-limit' in op
        }
        assert buckets[('POST', '/users/login')] == ['login', 'login_failures', 'write']
        assert buckets[('GET', '/users/pwned_range/{prefix}')] == ['pwned_range']
        assert buckets[('GET', '/navitia/journeys')] == ['navitia']
        assert buckets[('GET', '/navitia/journeyreachableroutes/start')] == [
            'navitia_job'
        ]
        assert ('GET', '/navitia/journeyreachableroutes/result/{job_id}') not in buckets
        assert ('GET', '/routes/{id}') not in buckets
        assert buckets[('POST', '/users/request_password_change')] == [
            'account_recovery',
            'account_recovery_email',
            'write',
        ]

    def test_values_follow_the_settings(self):
        app = create_fastapi_app(
            {
                'api.openapi': 'true',
                'rate_limiting.window_span': '600',
                'rate_limiting.limit': '7',
                'rate_limiting.limit_moderator': '70',
                'rate_limiting.limit_robot': '700',
                'rate_limiting.pwned_range_limit': '3',
            }
        )
        operations = _operations(_document(app))
        (write,) = operations[('POST', '/associations')]['x-rate-limit']
        assert write == {
            'bucket': 'write',
            'description': write['description'],
            'key': 'user',
            'limit': {'user': 7, 'moderator': 70, 'robot': 700},
            'window': 600,
            'settings': [
                'rate_limiting.limit',
                'rate_limiting.limit_moderator',
                'rate_limiting.limit_robot',
                'rate_limiting.window_span',
            ],
        }
        (pwned,) = operations[('GET', '/users/pwned_range/{prefix}')]['x-rate-limit']
        # a setting not set: the default of the code
        assert (pwned['key'], pwned['limit'], pwned['window']) == ('ip', 3, 600)

    def test_too_many_requests_response(self):
        # one 429 for the API and the proxy, which can answer it on any route
        document = _document(_app())
        response = document['components']['responses']['TooManyRequests']
        assert 'Retry-After' in response['headers']
        assert response['content']['application/json']['schema'] == {
            '$ref': '#/components/schemas/Errors'
        }
        assert 'any route' in response['description']

    def test_navitia_budget(self, monkeypatch, db_connection):
        # the routes calling Navitia in the request answer its 503 when the
        # daily budget is spent: those, and only those, declare it
        monkeypatch.setenv('NAVITIA_API_KEY', 'test-key')
        monkeypatch.setattr(
            'c2corg_api.views.navitia.consume_navitia_budget',
            Mock(
                side_effect=HTTPServiceUnavailable(
                    'navitia_budget_exceeded', headers={'Retry-After': '60'}
                )
            ),
        )
        monkeypatch.setattr(
            'c2corg_api.security.rate_limiting._is_anonymous_request_rate_limited',
            Mock(return_value=False),
        )
        # the jobs report the 503 in their result: not started here
        monkeypatch.setattr(
            'c2corg_api.views.navitia.start_job_background',
            Mock(return_value={'job_id': 'unknown'}),
        )
        # the coverage of the isochrones, without the areas of the database
        monkeypatch.setattr(
            'c2corg_api.views.navitia.get_coverage', Mock(return_value='fr-se')
        )
        configure_jobs_redis(settings)
        app = _app()
        operations = _operations(_document(app))
        client = Client(app)
        answered = set()
        for (_, path), operation in operations.items():
            if not path.startswith('/navitia/') or path.endswith('/progress/{job_id}'):
                continue
            response = client._client.get(
                path.replace('{job_id}', 'unknown'), params=_NAVITIA_PARAMETERS
            )
            if response.status_code == 503:
                assert response.headers['Retry-After'] == '60'
                answered.add(path)
            if '503' in operation['responses']:
                assert operation['responses']['503']['headers']['Retry-After']
        declared = {
            path
            for (_, path), operation in operations.items()
            if '503' in operation['responses'] and path.startswith('/navitia/')
        }
        assert (
            answered
            == declared
            == {
                '/navitia/journeys',
                '/navitia/isochronesreachableroutes',
                '/navitia/isochronesreachablewaypoints',
            }
        )

    def test_limited_reads_declare_it(self, monkeypatch, db_connection):
        # every client over every limit by address: the GET answering 429
        # are those declaring it
        monkeypatch.setattr(
            'c2corg_api.security.rate_limiting._is_anonymous_request_rate_limited',
            Mock(return_value=True),
        )
        # not the one of the tests (conftest.no_navitia_rate_limit)
        monkeypatch.setattr(
            'c2corg_api.web.navitia.navitia_rate_limited',
            rate_limiting.navitia_rate_limited,
        )
        monkeypatch.setattr(
            'c2corg_api.web.transport.client_rate_limited',
            rate_limiting.client_rate_limited,
        )
        # the timetables only count what is asked to Navitia: a stop and a line
        # it has
        monkeypatch.setattr(
            network,
            'find_stop',
            lambda _, i: network.KnownStop(i, 'Gare', 'fr-se', 6.1, 45.9),
        )
        monkeypatch.setattr(
            network,
            'find_line',
            lambda _, i: network.KnownLine(i, 'A', '', '', '', 'fr-se'),
        )
        app = _app()
        operations = _operations(_document(app))
        client = Client(app)
        for route in app.router.routes:
            if not isinstance(route, APIRoute) or 'GET' not in route.methods:
                continue
            operation = operations.get(('GET', route.path_format))
            if operation is None or 'security' in operation:
                continue
            params = {
                p['name']: _NAVITIA_PARAMETERS.get(p['name'], '1')
                for p in operation.get('parameters', [])
                if p['in'] == 'query' and p.get('required')
            }
            path = _sample_path(route).replace('/pwned_range/fr', '/pwned_range/0A1B2')
            response = client._client.get(path, params=params)
            declared = '429' in operation['responses']
            assert (response.status_code == 429) == declared, (
                route.path_format,
                response.status_code,
            )

    def test_limiters_are_marked(self):
        # a new call of a limiter needs `rate_limited` on its view (or on an
        # enclosing function): the document declares the 429 from it
        callers = list(_limiter_callers())
        assert callers
        unmarked = [
            (file, name)
            for file, name, marked in callers
            if not marked and (file, name) not in _MARKED_ELSEWHERE
        ]
        assert unmarked == [], 'mark them with security.rate_limiting.rate_limited'


class TestOpenApiExport:
    """The document CI publishes (scripts.export_openapi), see docs/openapi.md."""

    SERVER = 'https://api.example.org'

    def test_writes_the_served_document(self, tmp_path):
        output = tmp_path / 'openapi.json'
        assert (
            export_openapi.main(['--server-url', self.SERVER, '-o', str(output)]) == 0
        )
        text = output.read_text('utf-8')
        exported = json.loads(text)
        # what GET /openapi.json answers with the same settings
        settings = {
            **export_openapi.default_settings(),
            'api.openapi': 'true',
            'api.openapi.server_url': self.SERVER,
        }
        assert exported == _document(create_fastapi_app(settings))
        assert exported['servers'] == [{'url': self.SERVER}]
        # stable: sorted keys, indented, a final newline
        assert (
            text
            == json.dumps(exported, indent=2, sort_keys=True, ensure_ascii=False) + '\n'
        )

    def test_settings_of_a_deployment(self):
        # config/env.default, not the test values (test.ini.in): the limits
        # a deployment has unless its environment changes them
        login = _operations(export_openapi.document(export_openapi.default_settings()))[
            ('POST', '/users/login')
        ]
        limits = {r['bucket']: r['limit'] for r in login['x-rate-limit']}
        assert limits['login'] == 20
        assert limits['write'] == {'user': 50, 'moderator': 100, 'robot': 1000}

    def test_settings_of_a_config_file(self, tmp_path, capsys):
        # a rendered .ini (test.ini: 10000 logins), written to stdout
        assert export_openapi.main(['--config', test_configfile]) == 0
        document = json.loads(capsys.readouterr().out)
        login = _operations(document)[('POST', '/users/login')]
        limits = {r['bucket']: r['limit'] for r in login['x-rate-limit']}
        assert limits['login'] == 10000
        assert 'servers' not in document

    def test_a_missing_file_is_refused(self, tmp_path, capsys):
        for option in ('--env-file', '--config'):
            with pytest.raises(SystemExit) as raised:
                export_openapi.main([option, str(tmp_path / 'missing')])
            assert raised.value.code == 2
            assert 'no such file' in capsys.readouterr().err

    def test_references_are_expanded_from_the_files_only(self, tmp_path, monkeypatch):
        # `${ui_url}` from the env files read before, never from the
        # environment of the process
        monkeypatch.setenv('ui_url', 'https://shell.example.org')
        monkeypatch.setenv('not_in_the_files', 'shell')
        env_file = tmp_path / 'env.site'
        env_file.write_text(
            'ui_url=https://www.example.org\n'
            'cors_allowed_origins="${ui_url} ${not_in_the_files} ${none:-x}"\n',
            'utf-8',
        )
        settings = export_openapi.default_settings([env_file])
        assert settings['cors.allowed_origins'] == 'https://www.example.org  x'
