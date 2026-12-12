from c2corg_api.tests.contract.schemas import closed, operation_of, schema_errors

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
    # no response schema yet (#2878, phase 4)
    assert schema_errors('GET', '/health', 200, {'anything': 1}) == []
