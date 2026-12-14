from jsonschema import Draft202012Validator

from c2corg_api.tests.contract.schemas import (
    closed,
    media_type_errors,
    operation_of,
    schema_errors,
)

# the check of the answers against their response schema (schemas.py)


def test_operation_of_a_request():
    assert operation_of('GET', '/documents/changes') == ('GET', '/documents/changes')
    assert operation_of('GET', '/document/12/history/fr') == (
        'GET',
        '/document/{id}/history/{lang}',
    )
    assert operation_of('GET', '/no/such/route') is None


def test_a_matching_answer():
    body = {'feed': []}
    assert schema_errors('GET', '/documents/changes', 200, body) == []


def test_an_answer_that_drifted():
    # a missing key, a wrong type
    errors = schema_errors('GET', '/documents/changes', 200, {})
    assert errors == ["<body>: 'feed' is a required property"]
    body = {'feed': [], 'pagination_token': 12}  # nosec B105 (not a secret)
    errors = schema_errors('GET', '/documents/changes', 200, body)
    assert errors == ["pagination_token: 12 is not of type 'string'"]


def test_a_key_the_schema_does_not_name():
    body = {'feed': [], 'next': 'x'}
    errors = schema_errors('GET', '/documents/changes', 200, body)
    assert len(errors) == 1
    assert "'next' was unexpected" in errors[0]


def test_open_objects_stay_open():
    # a document holds the fields of its type
    body = {'documents': [{'document_id': 1, 'elevation': 1200}], 'total': 1}
    assert schema_errors('GET', '/waypoints', 200, body) == []
    assert closed({'type': 'object', 'additionalProperties': True}) == {
        'type': 'object',
        'additionalProperties': True,
    }


def test_untyped_answers_are_not_checked():
    # no response schema: here a status the operation does not declare
    assert schema_errors('GET', '/health', 201, {'anything': 1}) == []


def test_the_media_type_of_an_answer():
    # an answer that is not JSON has its own media type (RawAnswer)
    assert media_type_errors('GET', '/sitemaps.xml', 200, 'text/xml') == []
    assert media_type_errors('GET', '/sitemaps.xml', 200, 'application/json') == [
        'application/json answered, text/xml declared'
    ]
    assert media_type_errors('GET', '/sitemaps', 200, 'text/xml') == [
        'text/xml answered, application/json declared'
    ]
    path = '/navitia/journeyreachableroutes/progress/abc'
    assert media_type_errors('GET', path, 200, 'text/event-stream') == []
    # nothing declared: not checked
    assert media_type_errors('GET', '/health', 201, 'text/plain') == []


def test_an_archive_reviewer_as_the_api_writes_it():
    # _user (views.document_trash): the four keys, a removed user too
    for reviewer in (
        {'user_id': 1, 'name': 'Mod', 'forum_username': 'mod', 'moderator': True},
        {'user_id': 2, 'name': None, 'forum_username': None, 'moderator': False},
    ):
        body = {
            'url': 'https://example.com/gone',
            'archive': {'review': 'refused', 'reviewed_by': reviewer},
            'documents': [],
            'skipped': [],
        }
        route = '/documents/external-links/archive'
        assert schema_errors('POST', route, 200, body) == []


def test_the_formats_are_checked():
    # their checkers come with jsonschema[format-nongpl]: without them, any
    # string passes
    checker = Draft202012Validator.FORMAT_CHECKER
    assert checker.conforms('https://example.com/a', 'uri')
    assert not checker.conforms('not a uri', 'uri')
    assert checker.conforms('2026-12-13T06:00:00+00:00', 'date-time')
    assert not checker.conforms('yesterday', 'date-time')
