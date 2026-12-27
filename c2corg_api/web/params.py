"""Typed parameters of the routes, and their errors as the validators gave them."""
# A route with typed parameters lets FastAPI check them, and describe them in
# the OpenAPI document. Their errors keep the answer of the validators of
# views/validation.py: a 400 with the error envelope, the location
# `querystring` (also for the path parameters), the same names and messages
# (#2512).

import datetime
import math
from typing import Annotated, Any

from fastapi import Path
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from pydantic import AfterValidator, BeforeValidator, WithJsonSchema
from pydantic_core import PydanticCustomError

from c2corg_api.models.common import document_types
from c2corg_api.models.common.attributes import (
    default_langs,
    image_types,
    quality_types,
)
from c2corg_api.views.validation import parse_datetime, parse_int_safe
from c2corg_api.web.errors import error_response

# the largest integer of PostgreSQL
MAX_ID = 2**31 - 1


def _id(name):
    def parse(value):
        try:
            value = int(value)
        except TypeError, ValueError:
            value = -1
        if value < 0:
            raise PydanticCustomError('c2corg', f'invalid {name}')
        return value

    return parse


def _lang(value):
    if value not in default_langs:
        raise PydanticCustomError('c2corg', 'invalid lang')
    return value


def _int(name):
    def parse(value):
        try:
            return int(value)
        except TypeError, ValueError:
            raise PydanticCustomError('c2corg', f'invalid {name}') from None

    return parse


Id = Annotated[
    int, BeforeValidator(_id('id')), WithJsonSchema({'type': 'integer', 'minimum': 0})
]
VersionId = Annotated[
    int,
    BeforeValidator(_id('version_id')),
    WithJsonSchema({'type': 'integer', 'minimum': 0}),
]
Lang = Annotated[
    str,
    BeforeValidator(_lang),
    WithJsonSchema({'type': 'string', 'enum': list(default_langs)}),
]

# from 0: a negative one reached the database or Elasticsearch (500)
Offset = Annotated[
    int,
    BeforeValidator(_id('offset')),
    WithJsonSchema({'type': 'integer', 'minimum': 0}),
]
Limit = Annotated[
    int,
    BeforeValidator(_id('limit')),
    WithJsonSchema({'type': 'integer', 'minimum': 0}),
]


def integer(name):
    """Return the type of an integer parameter, `invalid <name>` if it is not."""
    return Annotated[
        int, BeforeValidator(_int(name)), WithJsonSchema({'type': 'integer'})
    ]


def natural(name):
    """Return the type of an integer parameter from 0, `invalid <name>` if not."""
    # as the validators of create_int_validator
    return Annotated[
        int,
        BeforeValidator(_id(name)),
        WithJsonSchema({'type': 'integer', 'minimum': 0}),
    ]


def positive(name):
    """Return the type of an integer parameter from 1, `invalid <name>` if not."""

    def parse(value):
        value = _int(name)(value)
        if value < 1:
            raise PydanticCustomError('c2corg', f'invalid {name}')
        return value

    return Annotated[
        int,
        BeforeValidator(parse),
        WithJsonSchema({'type': 'integer', 'minimum': 1}),
    ]


def comma_list(name, allowed):
    """Return the type of a list of values, comma separated (`r,w`), `invalid <name>`.

    An empty value is no value (no filter); the values are given once each,
    in their order.
    """

    def parse(value):
        values = [v for v in value.split(',') if v]
        if any(v not in allowed for v in values):
            raise PydanticCustomError('c2corg', f'invalid {name}')
        return list(dict.fromkeys(values)) or None

    return Annotated[
        str,
        AfterValidator(parse),
        WithJsonSchema({'type': 'string'}),
    ]


def id_list(name, most):
    """Return the type of a list of ids, comma separated (`1,2`), `invalid <name>`.

    An empty value is no value; the ids are given once each, `most` at most.
    """

    def parse(value):
        ids = [_id(name)(v) for v in value.split(',') if v]
        # a larger one is not an id: the database would refuse it
        if len(ids) > most or any(i > MAX_ID for i in ids):
            raise PydanticCustomError('c2corg', f'invalid {name}')
        return list(dict.fromkeys(ids)) or None

    return Annotated[str, AfterValidator(parse), WithJsonSchema({'type': 'string'})]


def quality_range(name):
    """Return the type of a range of qualities (`medium,great`), `invalid <name>`.

    As the `qa` filter of the document lists: from the first quality to the
    second one, or to the best one without a second; the qualities of the
    range once checked (`medium,fine,great`). An empty value is no value.
    """

    def parse(value):
        values = value.split(',') if value else []
        if len(values) > 2 or any(v not in quality_types for v in values):
            raise PydanticCustomError('c2corg', f'invalid {name}')
        if not values:
            return None
        first = quality_types.index(values[0])
        last = quality_types.index(values[1]) if len(values) == 2 else None
        return quality_types[first : None if last is None else last + 1]

    return Annotated[str, AfterValidator(parse), WithJsonSchema({'type': 'string'})]


def _doc_type(value):
    if value not in document_types.ALL:
        raise PydanticCustomError('c2corg', 'invalid doc_type')
    return value


# a document type (`w`, `r`...), as validate_document_type checked it
DocType = Annotated[
    str,
    BeforeValidator(_doc_type),
    WithJsonSchema({'type': 'string', 'enum': list(document_types.ALL)}),
]


def _image_type(value):
    if value not in image_types:
        raise PydanticCustomError('c2corg', 'invalid image_type')
    return value


# the type of an image: `collaborative`, `personal` or `copyright`
ImageType = Annotated[
    str,
    BeforeValidator(_image_type),
    WithJsonSchema({'type': 'string', 'enum': list(image_types)}),
]


def _day(name):
    def parse(value):
        try:
            return datetime.date.fromisoformat(value)
        except TypeError, ValueError:
            raise PydanticCustomError('c2corg', f'invalid {name}') from None

    return parse


def day(name):
    """Return the type of a date parameter (YYYY-MM-DD), `invalid <name>` if not."""
    return Annotated[
        datetime.date,
        BeforeValidator(_day(name)),
        WithJsonSchema({'type': 'string', 'format': 'date'}),
    ]


def _finite(name):
    def parse(value):
        try:
            value = float(value)
        except TypeError, ValueError:
            value = math.inf
        if not math.isfinite(value):
            raise PydanticCustomError('c2corg', f'invalid {name}')
        return value

    return parse


def finite(name):
    """Return the type of a finite number parameter, `invalid <name>` if not."""
    return Annotated[
        float, BeforeValidator(_finite(name)), WithJsonSchema({'type': 'number'})
    ]


def within(name, most):
    """Return the type of a number from -most to most, `invalid <name>` if not."""

    def parse(value):
        value = _finite(name)(value)
        if abs(value) > most:
            raise PydanticCustomError('c2corg', f'invalid {name}')
        return value

    return Annotated[
        float,
        BeforeValidator(parse),
        WithJsonSchema({'type': 'number', 'minimum': -most, 'maximum': most}),
    ]


def described(schema):
    """Return a parameter type FastAPI does not check, described with a schema."""
    # for the parameters still checked by the validators of the view
    return Annotated[Any, WithJsonSchema(schema)]


def _token(parse):
    # an empty token is no token, as validate_token did
    def validator(value):
        if not value:
            return None
        parsed = parse(value)
        if parsed is None:
            raise PydanticCustomError('c2corg', 'invalid format')
        return parsed

    return validator


def _feed_token(value):
    # `{id},{date and time}`, as validate_token read it
    parts = value.split(',')
    if len(parts) == 2:
        id, time = parse_int_safe(parts[0]), parse_datetime(parts[1])
        if id is not None and time:
            return id, time
    return None


# the token of the next page of a feed, or of the document changes: an empty
# token is none; parsed by the validators of views/validation.py
FeedToken = Annotated[
    Any,
    BeforeValidator(_token(_feed_token)),
    WithJsonSchema({'type': 'string'}),
]
ChangesToken = Annotated[
    Any,
    BeforeValidator(_token(parse_int_safe)),
    WithJsonSchema({'type': 'integer'}),
]

DocumentId = Annotated[Id, Path(description='The document id.')]
PathLang = Annotated[Lang, Path(description='The language of the locale.')]


async def validation_error(request, exc: RequestValidationError):
    """Answer invalid parameters with FastAPI's 422 (#2546)."""
    from c2corg_api.web.cors import origin_allowed

    # the origin is checked first, as Cornice did: a request from an origin
    # that is not allowed is refused (400, see web.cors), whatever its
    # parameters
    origin = request.headers.get('Origin')
    if origin and not origin_allowed(origin):
        return error_response([('header', 'Origin', f'{origin} not allowed')])
    return await request_validation_exception_handler(request, exc)
