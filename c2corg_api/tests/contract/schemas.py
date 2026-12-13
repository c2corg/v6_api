"""Check the answers of the contract tests against /openapi.json (#2878)."""
# The response schemas of the OpenAPI document are written by hand
# (web.responses), apart from the code that builds the answers: every JSON
# answer a contract test gets is checked against the schema of the 2xx answer
# of its operation, so that a schema that no longer matches the code fails.
# The operations without a response schema yet are not checked. An answer that
# is not JSON is checked for its media type only.
#
# The check is stricter than the document: an object whose schema lists its
# properties may not hold others, unless the schema says so
# (`additionalProperties`, e.g. the fields of a document, which depend on its
# type). A key added to an answer is then added to its model too.

import functools

from jsonschema import Draft202012Validator
from starlette.routing import Match

from c2corg_api.app import create_fastapi_app
from c2corg_api.tests.client import Client


@functools.cache
def _openapi():
    """Return an application serving its OpenAPI document, and the document."""
    app = create_fastapi_app({'api.openapi': 'true'})
    return app, Client(app).get('/openapi.json').json


def operation_of(method, path):
    """Return the (method, path template) of the operation answering a request."""
    app, document = _openapi()
    scope = {'type': 'http', 'method': method, 'path': path}
    for route in app.router.routes:
        match, _ = route.matches(scope)
        if match == Match.FULL:
            template = getattr(route, 'path_format', None)
            if template in document['paths']:
                return method, template
            return None
    return None


def response_schema(method, path, status):
    """Return the JSON schema of an answer of an operation, if it has one."""
    _, document = _openapi()
    operation = document['paths'][path].get(method.lower(), {})
    response = operation.get('responses', {}).get(str(status), {})
    return response.get('content', {}).get('application/json', {}).get('schema')


@functools.cache
def _validator(method, path, status):
    """Return the validator of an answer, None if it has no schema."""
    schema = response_schema(method, path, status)
    if not schema:
        return None
    _, document = _openapi()
    # the schema, with the components its references point to
    # (`#/components/schemas/...`)
    root = closed({**schema, 'components': document['components']})
    return Draft202012Validator(
        root, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def closed(schema):
    """Return a schema whose objects hold only the properties they list."""
    if not isinstance(schema, dict):
        return schema
    schema = dict(schema)
    if 'properties' in schema:
        schema['properties'] = {
            name: closed(value) for name, value in schema['properties'].items()
        }
        schema.setdefault('additionalProperties', False)
    for keyword in ('items', 'additionalProperties'):
        if isinstance(schema.get(keyword), dict):
            schema[keyword] = closed(schema[keyword])
    for keyword in ('anyOf', 'oneOf', 'allOf'):
        if keyword in schema:
            schema[keyword] = [closed(choice) for choice in schema[keyword]]
    if 'components' in schema:
        components = schema['components']
        schemas = components.get('schemas', {})
        schema['components'] = {
            **components,
            'schemas': {name: closed(value) for name, value in schemas.items()},
        }
    return schema


def schema_errors(method, url_path, status, body):
    """Return the errors of a JSON answer against the schema of its operation."""
    operation = operation_of(method, url_path)
    if operation is None:
        return []
    validator = _validator(*operation, status)
    if validator is None:
        return []
    return [
        f'{"/".join(map(str, error.absolute_path)) or "<body>"}: {error.message}'
        for error in validator.iter_errors(body)
    ]


def media_type_errors(method, url_path, status, media_type):
    """Return the errors of the media type of a 2xx answer against its operation."""
    # an answer that is not JSON is declared with its own media type
    # (web.responses.RawAnswer), and a JSON one as `application/json`
    operation = operation_of(method, url_path)
    if operation is None:
        return []
    _, document = _openapi()
    path, method = operation[1], operation[0]
    responses = document['paths'][path].get(method.lower(), {}).get('responses', {})
    declared = responses.get(str(status), {}).get('content', {})
    if declared and media_type not in declared:
        return [f'{media_type} answered, {", ".join(declared)} declared']
    return []


def check_schema(response):
    """Check a JSON answer against the 2xx response schema of its operation."""
    if not 200 <= response.status_int < 300:
        return
    request = response._response.request
    path = request.url.path
    if response.body:
        errors = media_type_errors(
            request.method, path, response.status_int, response.content_type
        )
        assert errors == [], (
            f'{request.method} {path}: the media type of the answer is not the '
            'one of its operation in /openapi.json (web.responses)'
        )
    if response.content_type != 'application/json' or not response.body:
        return
    errors = schema_errors(request.method, path, response.status_int, response.json)
    assert errors == [], (
        f'{request.method} {path}: the answer does not match its '
        'response schema in /openapi.json (web.responses)'
    )
