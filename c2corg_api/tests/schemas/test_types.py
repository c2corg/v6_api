"""The validation behaviours the schemas kept from Colander."""

import datetime
import json
import math

from c2corg_api.ext.wkb import geojson_from_wkbelement
from c2corg_api.schemas.base import DROP, Schema, validate
from c2corg_api.schemas.geometry import Geometry
from c2corg_api.schemas.types import (
    Bool,
    Date,
    DateTime,
    FiniteFloat,
    Float,
    Int,
    Map,
    OneOf,
    Seq,
    SmallInt,
    Str,
    email_check,
    function_check,
    url_check,
)


class Item(Schema):
    document_id: Int


class Example(Schema):
    required: Str(5)
    text: Str(5) = None
    choice: OneOf(['a', 'b']) = 'a'
    number: Int = None
    items: Seq(Str()) = None
    non_empty: Seq(Str(), min_length=1) = None
    mapping: Map(Item) = None
    date: Date = None
    datetime: DateTime = None
    flag: Bool = None
    ratio: Float = None
    finite: FiniteFloat = None
    dropped: Str() = DROP
    checked: Str(
        min_length=3,
        checks=[email_check, function_check(lambda v: 'x' not in v, 'No x')],
    ) = None
    point: Geometry(['POINT']) = None


def _messages(errors):
    # the errors as FastAPI answers them: the field, in the body, and its text
    assert all(error['loc'][0] == 'body' for error in errors)
    return {'.'.join(map(str, error['loc'][1:])): error['msg'] for error in errors}


def _check(body):
    validated, errors = validate(Example, {'required': 'r', **body})
    return validated, _messages(errors)


def _value(body, name):
    validated, errors = _check(body)
    assert errors == {}
    return validated[name]


def _error(body, name):
    validated, errors = _check(body)
    assert validated is None
    return errors[name]


class TestMissingValues:
    def test_required(self):
        # a missing field, or an empty one (left out): pydantic's text
        assert _messages(validate(Example, {})[1]) == {'required': 'Field required'}
        for value in (None, '', 0, False, []):
            assert _error({'required': value}, 'required') == 'Field required'

    def test_defaults(self):
        validated, _ = _check({})
        assert validated['choice'] == 'a'
        assert validated['text'] is None
        assert 'dropped' not in validated

    def test_empty_values_take_the_default(self):
        # any falsy value for a string, '' or [] for an integer, null for all
        assert _value({'text': ''}, 'text') is None
        assert _value({'text': 0}, 'text') is None
        assert _value({'number': ''}, 'number') is None
        assert _value({'number': []}, 'number') is None
        assert _value({'number': 0}, 'number') == 0
        assert _value({'choice': None}, 'choice') == 'a'
        assert _value({'items': []}, 'items') == []

    def test_empty_list_item_is_missing(self):
        assert _error({'items': [None]}, 'items.0') == 'Required'
        assert _error({'items': ['']}, 'items.0') == 'Required'


class TestConversions:
    def test_integer(self):
        assert _value({'number': '12'}, 'number') == 12
        assert _value({'number': 1.5}, 'number') == 1
        assert _value({'number': True}, 'number') == 1
        assert _error({'number': 'x'}, 'number') == '"x" is not a number'
        assert _error({'number': '1.5'}, 'number') == '"1.5" is not a number'

    def test_integer_range(self):
        # the range of an integer column, as pydantic's error types
        assert _value({'number': 2**31 - 1}, 'number') == 2**31 - 1
        assert _error({'number': 2**31}, 'number') == (
            'Greater than maximum value 2147483647'
        )
        assert _error({'number': -(2**31) - 1}, 'number') == (
            'Less than minimum value -2147483648'
        )

        class Small(Schema):
            number: SmallInt = None

        _, errors = validate(Small, {'number': '32768'})
        assert errors[0]['type'] == 'less_than_equal'
        assert errors[0]['ctx'] == {'le': 32767}
        _, errors = validate(Small, {'number': -32769})
        assert errors[0]['type'] == 'greater_than_equal'
        assert errors[0]['ctx'] == {'ge': -32768}
        assert validate(Small, {'number': -32768})[1] == []

    def test_string(self):
        assert _error({'text': 12}, 'text') == "12 is not a string: {'text': ''}"
        assert _error({'items': [5]}, 'items.0') == "5 is not a string: {'': ''}"
        assert _error({'text': 'abcdef'}, 'text') == 'Longer than maximum length 5'
        assert _error({'choice': 'c'}, 'choice') == '"c" is not one of a, b'

    def test_choice_items(self):
        class Choices(Schema):
            items: Seq(OneOf(['a', 'b'])) = None

        _, errors = validate(Choices, {'items': ['a', 'c']})
        assert _messages(errors) == {'items.1': '"c" is not one of a, b'}

    def test_sequence_and_mapping(self):
        assert _error({'items': 'abc'}, 'items') == '"abc" is not iterable'
        assert _error({'non_empty': []}, 'non_empty') == 'Shorter than minimum length 1'
        assert _error({'mapping': 'x'}, 'mapping') == (
            '"x" is not a mapping type: Does not implement dict-like functionality.'
        )
        assert _error({'mapping': {}}, 'mapping.document_id') == 'Field required'

    def test_boolean(self):
        for value in ('false', 'FALSE', '0', 0, False):
            assert _value({'flag': value}, 'flag') is False
        for value in ('true', 'no', 'off', '', 1, True):
            assert _value({'flag': value}, 'flag') is True

    def test_dates(self):
        expected = datetime.date(2016, 1, 1)
        for value in ('2016-01-01', '2016-1-1', '20160101', '2016-01-01T10:00:00'):
            assert _value({'date': value}, 'date') == expected
        for value in ('2016-13-01', '01/01/2016', ' 2016-01-01', '2016-01-01T25:00'):
            assert _error({'date': value}, 'date') == 'Invalid date'
        assert _value({'datetime': '2016-01-01T10:00:00'}, 'datetime') == (
            datetime.datetime(2016, 1, 1, 10, 0)
        )
        aware = _value({'datetime': '2016-01-01T10:00:00+02:00'}, 'datetime')
        assert aware.utcoffset() == datetime.timedelta(hours=2)

    def test_floats(self):
        assert _value({'ratio': '1e3'}, 'ratio') == 1000.0
        assert math.isnan(_value({'ratio': 'nan'}, 'ratio'))
        assert _value({'finite': 'nan'}, 'finite') is None
        assert _value({'finite': 'inf'}, 'finite') is None
        assert _error({'ratio': [1]}, 'ratio') == '"[1]" is not a number'


class TestChecks:
    def test_all_messages_are_joined(self):
        assert _error({'checked': 'x'}, 'checked') == (
            'Shorter than minimum length 3; Invalid email address; No x'
        )
        assert _value({'checked': 'a@b.org'}, 'checked') == 'a@b.org'


class Track(Schema):
    line: Geometry(['LINESTRING', 'MULTILINESTRING']) = None


def _coordinates(geometry):
    validated, errors = validate(Track, {'line': json.dumps(geometry)})
    assert errors == []
    return json.loads(geojson_from_wkbelement(validated['line']))['coordinates']


class TestMixedDimensions:
    def test_lowest_dimension_is_kept(self):
        for positions, expected in (
            ([[0, 0], [1, 1, 2]], [[0, 0], [1, 1]]),
            ([[0, 0, 5], [1, 1, 6, 7]], [[0, 0, 5], [1, 1, 6]]),
            ([[0, 0, 5, 6], [1, 1]], [[0, 0], [1, 1]]),
        ):
            line = {'type': 'LineString', 'coordinates': positions}
            assert _coordinates(line) == expected

    def test_same_dimension_is_unchanged(self):
        line = {'type': 'LineString', 'coordinates': [[0, 0, 5, 6], [1, 1, 7, 8]]}
        assert _coordinates(line) == [[0, 0, 5, 6], [1, 1, 7, 8]]

    def test_across_the_lines_of_a_multilinestring(self):
        lines = {
            'type': 'MultiLineString',
            'coordinates': [[[0, 0, 5, 6], [1, 1, 7, 8]], [[2, 2], [3, 3]]],
        }
        assert _coordinates(lines) == [[[0, 0], [1, 1]], [[2, 2], [3, 3]]]


class TestGeometry:
    def test_point(self):
        point = _value(
            {'point': json.dumps({'type': 'Point', 'coordinates': [1, 2]})}, 'point'
        )
        assert point.srid == 3857
        assert _value({'point': ''}, 'point') is None

    def test_4d_point(self):
        point = json.dumps({'type': 'Point', 'coordinates': [1, 2, 3, 4]})
        assert _value({'point': point}, 'point') is not None

    def test_invalid(self):
        five = json.dumps({'type': 'Point', 'coordinates': [1, 2, 3, 4, 5]})
        assert _error({'point': five}, 'point').startswith('Invalid geometry: ')
        assert _error({'point': 'not json'}, 'point') == 'Invalid geometry: not json'
        line = json.dumps({'type': 'LineString', 'coordinates': [[0, 0], [1, 1]]})
        assert _error({'point': line}, 'point') == (
            "Invalid geometry type. Expected: ['POINT']. Got: LINESTRING."
        )


def test_url_check_refuses_other_schemes():
    """Test that a URL field refuses the schemes other than http(s)."""
    # as browsers read them: spaces and control characters ignored
    for value in (
        'javascript:alert(1)',
        ' JaVaScRiPt:x',
        'java\tscript:x',
        'java\nscript:x',
        '\x01javascript:x',
        'data:text/html,x',
        'vbscript:x',
        'mailto:a@example.org',
    ):
        assert url_check(value) == 'Only http and https URLs', value


def test_url_check_keeps_http_and_texts():
    """Test that a URL field keeps http(s) URLs and values without scheme."""
    # the values of the production that have no scheme: domains, addresses, texts
    for value in (
        'http://example.org',
        'HTTPS://example.org/a?b',
        '  https://example.org',
        'www.example.org/page',
        'someone@example.org',
        'in renovation',
        '[a link](https://example.org)',
    ):
        assert url_check(value) is None, value
