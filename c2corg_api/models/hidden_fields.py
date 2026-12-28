"""The fields a document does not show by its type, cleared when it is saved."""

# A waypoint shows the fields of its type, a route or an outing those of its
# activities (see views.document_schemas): the API returns only those, the
# forms edit only those. A value kept in another one (a hut changed into a
# bivouac, the ratings of a mountain climbing route filled into a rock
# climbing outing) is seen by nobody, but the search filters, the statistics
# and the links of the texts still find it: it is cleared on every save, to
# its column default (glacier_gear: "no") or null.

from sqlalchemy import inspect

from c2corg_api.models.common.fields_outing import fields_outing
from c2corg_api.models.common.fields_route import fields_route
from c2corg_api.models.common.fields_waypoint import fields_waypoint
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.waypoint import WAYPOINT_TYPE

LOCALE_PREFIX = 'locales.'

# by type of document: the fields by type or activity, and the types or
# activities of a document
TYPE_FIELDS = {
    WAYPOINT_TYPE: (fields_waypoint, lambda document: [document.waypoint_type]),
    ROUTE_TYPE: (fields_route, lambda document: document.activities),
    OUTING_TYPE: (fields_outing, lambda document: document.activities),
}


def hidden_fields(document):
    """Return the fields a document does not show: (fields, locale fields)."""
    if document.type not in TYPE_FIELDS:
        return set(), set()
    fields, types_of = TYPE_FIELDS[document.type]
    types = [t for t in types_of(document) or () if t in fields]
    if not types:
        # no type nor activity (old versions): every field is shown, as the
        # schemas do
        return set(), set()
    every = set().union(*(settings['fields'] for settings in fields.values()))
    shown = set().union(*(fields[t]['fields'] for t in types))
    hidden = every - shown
    return (
        {f for f in hidden if '.' not in f},
        {f[len(LOCALE_PREFIX) :] for f in hidden if f.startswith(LOCALE_PREFIX)},
    )


def clear_hidden_fields(document):
    """Clear the values of the fields a document (model) does not show."""
    document_fields, locale_fields = hidden_fields(document)
    for field in document_fields:
        _clear(document, field)
    for locale in document.locales or ():
        for field in locale_fields:
            _clear(locale, field)


def _clear(obj, field):
    columns = inspect(type(obj)).columns
    if field not in columns:
        return
    column = columns[field]
    value = column.default.arg if column.default is not None else None
    # set only a change: an unchanged value makes no new version
    if getattr(obj, field) != value:
        setattr(obj, field, value)
