"""The examples of the OpenAPI document (web.examples): valid, and accepted."""
# Every example of a request body or of a query parameter is checked against
# the schema it illustrates, with the validator and the format checks of the
# contract tests (contract/schemas.py). The examples of the bodies are then
# sent to the API, in the order of their story (an account, a summit, a route
# on it, an outing...), with the ids of the documents the test creates, and
# the query examples of each listing, together as "Try it out" sends them:
# "Try it out" starts from a request the API accepts.

import copy
from unittest.mock import Mock, patch

import pytest
from jsonschema import Draft202012Validator

from c2corg_api.tests import auth_headers, extract_nonce, send_json
from c2corg_api.tests.client import Client
from c2corg_api.tests.contract.schemas import closed
from c2corg_api.tests.test_openapi import _METHODS, _app, _document
from c2corg_api.web import examples


@pytest.fixture(scope='module')
def document():
    return _document(_app())


def _examples(document):
    """Yield (where, example, schema) for every example of the document."""
    for path, item in document['paths'].items():
        for method, operation in item.items():
            if method not in _METHODS:
                continue
            body = operation.get('requestBody', {}).get('content', {})
            for media_type, content in body.items():
                for name, example in content.get('examples', {}).items():
                    where = f'{method.upper()} {path} body {media_type} {name}'
                    yield where, example, content['schema']
            for parameter in operation.get('parameters', []):
                for name, example in parameter.get('examples', {}).items():
                    where = (
                        f'{method.upper()} {path} {parameter["in"]} '
                        f'{parameter["name"]} {name}'
                    )
                    yield where, example, parameter['schema']


# the keys of a body its schema does not list, but the validators of the
# route read: the password and the captcha of a registration
# (views.user.validate_json_password, validate_captcha)
_READ_BY_VALIDATORS = {
    ('POST', '/users/register'): {'password', 'captcha'},
}


def _validator(document, schema, extra=()):
    # closed: a key the schema does not list is a typo of the example
    schema = closed({**schema, 'components': document['components']})
    if extra:
        schema['properties'] = {
            **schema.get('properties', {}),
            **{key: {} for key in extra},
        }
    return Draft202012Validator(
        schema, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def _resolved(document, schema):
    ref = schema.get('$ref')
    if ref:
        return _resolved(
            document, document['components']['schemas'][ref.split('/')[-1]]
        )
    return schema


def test_examples_match_their_schemas(document):
    """Every example is valid against the schema of its body or parameter."""
    checked = 0
    errors = []
    for where, example, schema in _examples(document):
        assert set(example) <= {'summary', 'description', 'value'}, where
        assert example.get('summary'), f'{where}: no summary'
        method, path = where.split(' ')[:2]
        extra = _READ_BY_VALIDATORS.get((method, path), ())
        if extra:
            schema = _resolved(document, schema)
        validator = _validator(document, schema, extra)
        errors += [
            f'{where}: {error.json_path}: {error.message}'
            for error in validator.iter_errors(example['value'])
        ]
        checked += 1
    assert not errors, '\n'.join(errors)
    assert checked > 50


# the operations whose body has an example, at least
BODIES = {
    ('POST', '/users/login'),
    ('POST', '/users/register'),
    ('POST', '/associations'),
    ('DELETE', '/associations'),
    ('POST', '/users/follow'),
    ('POST', '/users/unfollow'),
    *(
        operation
        for prefix in ('waypoints', 'routes', 'outings', 'images', 'articles')
        for operation in (('POST', f'/{prefix}'), ('PUT', f'/{prefix}/{{id}}'))
    ),
}
# the query parameters with an example, at least, by operation
PARAMETERS = {
    ('GET', '/search'): {'q', 'pl', 'limit', 't'},
    ('GET', '/waypoints'): {'q', 'pl', 'bbox', 'limit', 'offset', 'wtyp'},
    ('GET', '/routes'): {'q', 'pl', 'bbox', 'limit', 'offset', 'act', 'a'},
    ('GET', '/outings'): {'q', 'pl', 'bbox', 'limit', 'offset', 'act', 'a', 'date'},
    ('GET', '/images'): {'q', 'pl', 'bbox', 'limit', 'offset', 'act'},
    ('GET', '/articles'): {'q', 'pl', 'limit', 'offset', 'act'},
}


def test_main_operations_have_examples(document):
    """The main bodies and query parameters keep their examples."""
    missing = []
    for method, path in sorted(BODIES):
        operation = document['paths'][path][method.lower()]
        content = operation['requestBody']['content']['application/json']
        if not content.get('examples'):
            missing.append(f'{method} {path}: body')
    for (method, path), names in sorted(PARAMETERS.items()):
        operation = document['paths'][path][method.lower()]
        with_examples = {
            p['name'] for p in operation.get('parameters', []) if p.get('examples')
        }
        missing += [
            f'{method} {path}: {name}' for name in sorted(names - with_examples)
        ]
    assert not missing, '\n'.join(missing)


def test_no_box_example_for_documents_without_place(document):
    """`bbox` has no example where it would find nothing (no geometry)."""
    for prefix in ('articles', 'books'):
        parameters = document['paths'][f'/{prefix}']['get']['parameters']
        bbox = next(p for p in parameters if p['name'] == 'bbox')
        assert 'examples' not in bbox


def _body(document, method, path):
    content = document['paths'][path][method.lower()]['requestBody']['content']
    (example,) = content['application/json']['examples'].values()
    return copy.deepcopy(example['value'])


# the keys holding the id of a document, or of a user
_ID_KEYS = {
    'document_id',
    'main_waypoint_id',
    'parent_document_id',
    'child_document_id',
    'user_id',
}


def _with_ids(value, ids):
    """Return a body with the ids of the examples replaced by those of the test."""
    if isinstance(value, dict):
        return {
            key: ids.get(item, item) if key in _ID_KEYS else _with_ids(item, ids)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_with_ids(item, ids) for item in value]
    return value


# the document types in the order of the story: a document is created before
# those associated to it
_TYPES = ['waypoints', 'routes', 'outings', 'images', 'articles', 'books', 'xreports']


# more writes than the rate limit of the tests allows (test.ini)
@patch('c2corg_api.security.rate_limiting.rate_limit_error', return_value=None)
@patch('c2corg_api.views.image.requests.post', return_value=Mock(status_code=200))
@patch('c2corg_api.emails.email_service.EmailService._send_email')
@pytest.mark.usefixtures('discourse')
def test_body_examples_are_accepted(
    send_email, _image_backend, _rate_limit, client: Client, user_ids, document
):
    """The examples of the bodies, sent to the API, are accepted."""
    # an account: registered, its email validated, then logged in
    body = _body(document, 'POST', '/users/register')
    send_json(client, 'post', '/users/register', body)
    nonce = extract_nonce(send_email, 'validate_register_email')
    send_json(client, 'post', f'/users/validate_register_email/{nonce}', {})
    token = send_json(
        client, 'post', '/users/login', _body(document, 'POST', '/users/login')
    ).json['token']
    assert token

    # the documents, created by a user then updated with the versions read
    headers = auth_headers(username='contributor')
    ids = {
        examples.USER_ID: user_ids['contributor'],
        examples.OTHER_USER_ID: user_ids['contributor2'],
    }
    for prefix in _TYPES:
        body = _with_ids(_body(document, 'POST', f'/{prefix}'), ids)
        created = send_json(client, 'post', f'/{prefix}', body, headers=headers).json
        ids[examples.IDS[prefix]] = created['document_id']

        body = _with_ids(_body(document, 'PUT', f'/{prefix}/{{id}}'), ids)
        path = f'/{prefix}/{created["document_id"]}'
        send_json(client, 'put', path, body, headers=headers)
        updated = client.get(path, params={'e': '1'}).json
        assert {locale['lang'] for locale in updated['locales']} == {
            locale['lang'] for locale in body['document']['locales']
        }

    # an association made, then removed; a user followed, then no longer
    for method, path in [
        ('post', '/associations'),
        ('delete', '/associations'),
        ('post', '/users/follow'),
        ('post', '/users/unfollow'),
    ]:
        body = _with_ids(_body(document, method.upper(), path), ids)
        send_json(client, method, path, body, headers=headers)


def _query(parameters):
    """Return the query "Try it out" sends: the first example of each parameter."""
    query = {}
    for parameter in parameters:
        if parameter['in'] != 'query' or not parameter.get('examples'):
            continue
        value = next(iter(parameter['examples'].values()))['value']
        # a list: comma separated (`style: form`, `explode: false`)
        query[parameter['name']] = (
            ','.join(map(str, value)) if isinstance(value, list) else str(value)
        )
    return query


def test_query_examples_are_accepted(client: Client, document):
    """The examples of the query parameters, sent together, answer 200."""
    checked = 0
    for path, item in document['paths'].items():
        operation = item.get('get')
        if operation is None or '{' in path:
            continue
        query = _query(operation.get('parameters', []))
        if not query:
            continue
        # as a user where a token is required (the profiles)
        headers = (
            auth_headers(username='contributor') if operation.get('security') else None
        )
        response = client.get(path, params=query, headers=headers, expect_errors=True)
        assert response.status_code == 200, (path, query, response.body)
        checked += 1
    assert checked >= len(PARAMETERS)
