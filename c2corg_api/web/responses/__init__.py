"""The answers of the API, as Pydantic models, for the OpenAPI document."""
# The models describe the JSON the views answer (#2878). They are not FastAPI
# `response_model`s: the views return their dicts as they are, nothing filters
# or validates them at run time. The contract tests check every answer they
# get against the schema of its route (tests/contract).
#
# A route names its answer with `response_schema` on its endpoint: a model of
# this package. web.openapi adds the schemas of these models (and of the
# models they use) to `components.schemas`, under the name of their class.
# An answer that is not JSON (XML, PDF, plain text, server-sent events, a
# redirect) is a `RawAnswer` instead, named with `raw_answer`.
#
# The schemas are written as the hand-written ones they replace were:
# - a field with a default (e.g. `= None`) is optional (not `required`), and
#   the default is not shown: the views leave out some keys, they do not fill
#   them with a value;
# - `X | None` is `type: [X, 'null']`;
# - the fields have no `title`, a model has its class name as title and its
#   docstring as description (or `description` in `json_schema_extra`, for
#   one longer than a line);
# - an `Inline` model has no schema of its own: its schema is written where
#   it is used, as a small object of another answer.

import copy
from dataclasses import dataclass, field
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema
from pydantic.json_schema import GenerateJsonSchema, NoDefault, models_json_schema

# where the schemas are, in the OpenAPI document
REF_TEMPLATE = '#/components/schemas/{model}'

# a JSON object, of any keys
JsonObject = Annotated[dict[str, Any], WithJsonSchema({'type': 'object'})]


def uri(description=None, required=True):
    """Return a field holding an absolute URL."""
    extra = {'format': 'uri'}
    if required:
        return Field(description=description, json_schema_extra=extra)
    return Field(None, description=description, json_schema_extra=extra)


class ResponseModel(BaseModel):
    """The base of the models of the answers."""

    # the answers may hold more keys than a model describes
    model_config = ConfigDict(extra='ignore')


class Empty(ResponseModel):
    """An empty object: the action is done."""

    model_config = ConfigDict(extra='forbid')


class Inline(ResponseModel):
    """A small object of an answer: written where it is used."""


class ResponseSchema(GenerateJsonSchema):
    """The JSON schema of the answers, as the API writes them."""

    def get_default_value(self, schema):
        # optional, without a default value: the key may be left out
        return NoDefault

    def field_title_should_be_set(self, schema):
        return False

    def literal_schema(self, schema):
        # `enum` for a single value too, as for several
        json_schema = super().literal_schema(schema)
        if 'const' in json_schema:
            json_schema['enum'] = [json_schema.pop('const')]
        return json_schema


def _inline_names():
    """Return the names of the `Inline` models."""
    names = set()
    classes = [Inline]
    while classes:
        cls = classes.pop()
        names.add(cls.__name__)
        classes.extend(cls.__subclasses__())
    return names


def _inline(value, definitions, names):
    """Replace the references to the inline models by their schemas."""
    if isinstance(value, list):
        return [_inline(item, definitions, names) for item in value]
    if not isinstance(value, dict):
        return value
    ref = value.get('$ref', '')
    name = ref.rsplit('/', 1)[-1]
    if name in names:
        schema = copy.deepcopy(definitions[name])
        schema.pop('title', None)
        # the keys next to the reference (a description...)
        schema.update({k: v for k, v in value.items() if k != '$ref'})
        return _inline(schema, definitions, names)
    return {k: _inline(v, definitions, names) for k, v in value.items()}


def _nullable(value):
    """Write `anyOf: [X, null]` as `type: [X, 'null']` where X has a type."""
    if isinstance(value, list):
        return [_nullable(item) for item in value]
    if not isinstance(value, dict):
        return value
    value = {k: _nullable(v) for k, v in value.items()}
    choices = value.get('anyOf')
    if isinstance(choices, list) and len(choices) == 2 and {'type': 'null'} in choices:
        (other,) = [c for c in choices if c != {'type': 'null'}]
        if isinstance(other.get('type'), str) and '$ref' not in other:
            # the keys next to anyOf (a description...) win
            merged = {**other, **{k: v for k, v in value.items() if k != 'anyOf'}}
            merged['type'] = [other['type'], 'null']
            if 'enum' in merged:
                merged['enum'] = [*merged['enum'], None]
            return merged
    return value


def components(models):
    """Return the references to `models` and the schemas they need."""
    # models_json_schema: the models and the ones they use, by name
    models = list(dict.fromkeys(models))
    keys, top = models_json_schema(
        [(model, 'serialization') for model in models],
        ref_template=REF_TEMPLATE,
        schema_generator=ResponseSchema,
    )
    definitions = top.get('$defs', {})
    names = _inline_names() & set(definitions)
    schemas = {
        name: _nullable(_inline(schema, definitions, names))
        for name, schema in definitions.items()
        if name not in names
    }
    refs = {model: keys[(model, 'serialization')] for model in models}
    return refs, schemas


@dataclass
class RawAnswer:
    """An answer that is not JSON: its status, media type, schema and headers.

    `endpoint.raw_answer = RawAnswer(...)`, as `response_schema` for a JSON
    one: the media type is the one the view answers (`text/xml`,
    `application/pdf`...), the schema that of the body (`{'type': 'string'}`,
    with `format: binary` for bytes). A redirect has no media type: its
    `headers` (`Location`) tell where to go.
    """

    description: str
    media_type: str | None = None
    schema: dict = field(default_factory=dict)
    status: int = 200
    headers: dict = field(default_factory=dict)

    def response(self):
        """Return the OpenAPI response object of the answer."""
        answer = {'description': self.description}
        if self.headers:
            answer['headers'] = copy.deepcopy(self.headers)
        if self.media_type:
            answer['content'] = {
                self.media_type: {'schema': copy.deepcopy(self.schema)}
            }
        return answer
