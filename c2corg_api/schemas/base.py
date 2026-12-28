"""Schema base class, body validator, and the mapping to SQLAlchemy models."""

from fastapi.encoders import jsonable_encoder
from pydantic import (
    BaseModel,
    ConfigDict,
    ValidationError,
    create_model,
    model_validator,
)
from sqlalchemy import inspect

from c2corg_api.models.schema_utils import (
    default_fields_doc,
    default_fields_geometry,
    default_fields_locale,
    split_fields,
)
from c2corg_api.schemas.types import Empty, Map, Str, check_mapping
from c2corg_api.views.resource import extract_body


class Schema(BaseModel):
    """Base class of the request schemas."""

    # unknown fields are ignored, as Colander did; geometries are WKBElements
    model_config = ConfigDict(extra='ignore', arbitrary_types_allowed=True)

    @model_validator(mode='before')
    @classmethod
    def _missing_values(cls, data):
        """Remove the values Colander treats as missing (see `types.Empty`)."""
        data = check_mapping(data)
        result = dict(data)
        for name, field in cls.model_fields.items():
            if name not in data:
                continue
            rules = [m for m in field.metadata if isinstance(m, Empty)]
            is_empty = rules[0].is_empty if rules else (lambda value: value is None)
            if is_empty(data[name]):
                del result[name]
        return result


def validation_errors(error):
    """Return the errors of the body, as FastAPI answers them."""
    # as FastAPI's validation of a body: in the body, without the url of
    # pydantic's documentation, and in JSON (ctx may hold an exception); but
    # without the values sent (`input`): the error of a missing key holds the
    # whole body (a password with it), and a number out of the range of JSON
    # (`1e1000`, read as inf) would fail the answer
    return jsonable_encoder(
        [
            {**{k: v for k, v in e.items() if k != 'input'}, 'loc': ('body', *e['loc'])}
            for e in error.errors(include_url=False)
        ]
    )


class _Drop:
    def __repr__(self):
        return 'DROP'


# default of a field left out of the validated data when it is missing, like
# `colander.drop`
DROP = _Drop()


def _without_dropped(value):
    if isinstance(value, dict):
        return {k: _without_dropped(v) for k, v in value.items() if v is not DROP}
    if isinstance(value, list):
        return [_without_dropped(item) for item in value]
    return value


def validate(schema, data):
    """Validate `data` against `schema`; return (validated dict, errors)."""
    try:
        validated = schema.model_validate(data)
    except ValidationError as e:
        return None, validation_errors(e)
    # DROP is not of the field's type: no serializer warning about it
    return _without_dropped(validated.model_dump(warnings=False)), []


def body_validator(schema):
    """Return a validator of the JSON body against `schema`."""
    # It replaces `schema=...` with `colander_body_validator` in a view: the
    # validated fields go into `request.validated`, the errors into
    # `request.invalid`, answered with a 422 (#2546).

    def validator(request, **kwargs):
        body = extract_body(request)
        if request.invalid:
            # not a JSON body: extract_body reported it (and returned {})
            return
        validated, errors = validate(schema, body)
        request.invalid.extend(errors)
        if validated is not None:
            request.validated.update(validated)

    # read by the OpenAPI document: the body of the route
    validator.schema = schema
    return validator


def create_schema(document_schema, associations_schema):
    """Return the schema of a creation: the document with its associations."""
    return create_model(
        f'{document_schema.__name__}Create',
        __base__=document_schema,
        associations=(Map(associations_schema), None),
    )


def update_schema(create):
    """Return the schema of an update: a message and the document."""
    return create_model(
        f'{create.__name__}Update',
        __base__=Schema,
        # stored in history_metadata.comment, a varchar(200)
        message=(Str(200), ''),
        document=(Map(create), ...),
    )


class ModelSchema:
    """Map a schema to an SQLAlchemy model, like a ColanderAlchemy schema."""

    # `dictify` reads the fields of the schema from a model instance (to
    # serialize it), `objectify` builds a model instance from validated data.
    # `children` gives the ModelSchema of the relationships (locales, geometry).

    def __init__(self, model, schema, children=None, fields=None):
        self.model = model
        self.schema = schema
        self.children = children or {}
        self.fields = list(schema.model_fields) if fields is None else list(fields)

    def dictify(self, obj):
        result = {}
        for name in self.fields:
            if not hasattr(obj, name):
                # e.g. an archive has no locales or geometry relationship
                continue
            value = getattr(obj, name)
            child = self.children.get(name)
            if child is not None and value is not None:
                if isinstance(value, (list, tuple)) or hasattr(value, 'append'):
                    value = [child.dictify(item) for item in value]
                else:
                    value = child.dictify(value)
            result[name] = value
        return result

    def objectify(self, data):
        mapper = inspect(self.model)
        obj = self.model()
        for name, value in data.items():
            if not mapper.has_property(name):
                # not a model attribute (e.g. associations)
                continue
            child = self.children.get(name)
            if child is not None and value is not None:
                if isinstance(value, list):
                    value = [child.objectify(item) for item in value]
                else:
                    value = child.objectify(value)
            setattr(obj, name, value)
        return obj

    def restrict(self, all_fields):
        """Return a copy limited to the given fields, like `restrict_schema`."""
        fields, geom_fields, locale_fields = split_fields(all_fields)
        children = {}
        kept = []
        for name in self.fields:
            if name == 'geometry':
                if geom_fields:
                    kept.append(name)
                    children[name] = self.children[name].only(
                        geom_fields + default_fields_geometry
                    )
            elif name == 'locales':
                kept.append(name)
                children[name] = self.children[name].only(
                    locale_fields + default_fields_locale
                )
            elif name in fields or name in default_fields_doc:
                kept.append(name)
        return ModelSchema(self.model, self.schema, children, kept)

    def only(self, names):
        """Return a copy with only the given fields, in the schema's order."""
        return ModelSchema(
            self.model,
            self.schema,
            self.children,
            [name for name in self.fields if name in names],
        )
