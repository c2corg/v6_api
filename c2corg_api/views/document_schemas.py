from functools import cache

from c2corg_api.models.area import AREA_TYPE, Area
from c2corg_api.models.article import ARTICLE_TYPE, Article
from c2corg_api.models.book import BOOK_TYPE, Book
from c2corg_api.models.common import attributes
from c2corg_api.models.common.fields_area import fields_area
from c2corg_api.models.common.fields_article import fields_article
from c2corg_api.models.common.fields_book import fields_book
from c2corg_api.models.common.fields_image import fields_image
from c2corg_api.models.common.fields_outing import fields_outing
from c2corg_api.models.common.fields_route import fields_route
from c2corg_api.models.common.fields_topo_map import fields_topo_map
from c2corg_api.models.common.fields_user_profile import fields_user_profile
from c2corg_api.models.common.fields_waypoint import fields_waypoint
from c2corg_api.models.common.fields_xreport import fields_xreport
from c2corg_api.models.image import IMAGE_TYPE, Image
from c2corg_api.models.outing import OUTING_TYPE, Outing, OutingLocale
from c2corg_api.models.route import ROUTE_TYPE, Route, RouteLocale
from c2corg_api.models.topo_map import MAP_TYPE, TopoMap
from c2corg_api.models.user_profile import (
    USERPROFILE_TYPE,
    UserProfile,
)
from c2corg_api.models.waypoint import (
    HUT_CATEGORY_FIELDS,
    WAYPOINT_TYPE,
    Waypoint,
    WaypointLocale,
    hut_category,
)
from c2corg_api.models.xreport import (
    XREPORT_TYPE,
    Xreport,
    XreportLocale,
)
from c2corg_api.schemas.area import area_listing_schema
from c2corg_api.schemas.article import article_listing_schema
from c2corg_api.schemas.book import book_listing_schema
from c2corg_api.schemas.image import image_listing_schema
from c2corg_api.schemas.outing import outing_schema
from c2corg_api.schemas.route import route_schema
from c2corg_api.schemas.topo_map import topo_map_listing_schema
from c2corg_api.schemas.user_profile import user_profile_listing_schema
from c2corg_api.schemas.waypoint import waypoint_schema
from c2corg_api.schemas.xreport import xreport_listing_schema
from c2corg_api.views import set_author


class GetDocumentsConfig:
    def __init__(
        self,
        document_type,
        clazz,
        schema,
        clazz_locale=None,
        fields=None,
        listing_fields=None,
        adapt_schema=None,
        include_areas=True,
        include_img_count=False,
        set_custom_fields=None,
        load_fields=(),
        adapt_json=None,
        cache_key_type=None,
    ):
        self.document_type = document_type
        self.clazz = clazz
        self.schema = schema
        self.clazz_locale = clazz_locale
        self.adapt_schema = adapt_schema
        self.include_areas = include_areas
        self.include_img_count = include_img_count
        self.set_custom_fields = set_custom_fields
        # called with each document as json dict, before it is cached
        self.adapt_json = adapt_json
        # distinguishes the cached listing values of configs of the same type
        self.cache_key_type = cache_key_type or document_type

        self._set_load_only_fields(fields, listing_fields)
        # read to compute a field of the listings (set_custom_fields), not given as such
        self.fields_document.update(load_fields)

    def _set_load_only_fields(self, fields, listing_fields):
        if not listing_fields:
            listing_fields = self._collect_listing_fields(fields)

        self.fields_document = set(['version', 'protected'])
        self.fields_geometry = set(['version'])
        self.fields_locales = set(['version', 'lang'])

        for field in listing_fields:
            if field in ['locales', 'geometry']:
                # used for validation, but should be skipped by sqlAlchemy
                pass
            elif field.startswith('locales.'):
                self.fields_locales.add(field.replace('locales.', ''))
            elif field.startswith('geometry.'):
                self.fields_geometry.add(field.replace('geometry.', ''))
            else:
                self.fields_document.add(field)

    def _collect_listing_fields(self, fields):
        listing_fields = set()

        for _, type_config in fields.items():
            listing_fields = listing_fields.union(type_config['listing'])

        return listing_fields

    def get_load_only_fields(self):
        """Return the document fields needed by the listing views.

        Return the fields for a document type that are needed to query
        documents for the listing views.
        """
        return self.fields_document

    def get_load_only_fields_locales(self):
        """Return the locale fields needed by the listing views.

        Return the locales fields for a document type that are needed to
        query documents for the listing views.
        """
        return self.fields_locales

    def get_load_only_fields_geometry(self):
        """Return the geometry fields needed by the listing views.

        Return the geometry fields for a document type that are needed to
        query documents for the listing views.
        """
        return self.fields_geometry


def make_schema_adaptor(adapt_schema_for_type, type_field, field_list_type):
    """Return a function adapting a base schema to a document type.

    Returns a function which adapts a base schema to a specific document
    type, e.g. it returns a function which turns the base schema for waypoints
    into a schema which contains only the fields for the waypoint type
    "summit".
    """

    def adapt_schema(_base_schema, document):
        return adapt_schema_for_type(getattr(document, type_field), field_list_type)

    return adapt_schema


def get_all_fields(fields, activities, field_list_type):
    """Return all fields needed for the given list of activities."""
    fields_list = [
        fields.get(activity).get(field_list_type)
        for activity in activities
        if fields.get(activity)
    ]

    # turn a list of lists [['a', 'b'], ['b', 'c'], ['d']] into a flat set
    # ['a', 'b', 'c', 'd']
    return set(sum(fields_list, []))


# areas


area_documents_config = GetDocumentsConfig(
    AREA_TYPE,
    Area,
    area_listing_schema,
    listing_fields=fields_area['listing'],
    include_areas=False,
)


# articles


article_documents_config = GetDocumentsConfig(
    ARTICLE_TYPE,
    Article,
    article_listing_schema,
    listing_fields=fields_article['listing'],
    include_areas=False,
)


# books


book_documents_config = GetDocumentsConfig(
    BOOK_TYPE,
    Book,
    book_listing_schema,
    listing_fields=fields_book['listing'],
    include_areas=False,
)


# images


image_documents_config = GetDocumentsConfig(
    IMAGE_TYPE, Image, image_listing_schema, listing_fields=fields_image['listing']
)


# outings


def adapt_outing_schema_for_activities(activities, field_list_type):
    """Get the schema for a set of activities.

    `field_list_type` should be either "fields" or "listing".
    """
    if not activities:
        # `activities` is a required field, so it should not be empty.
        # but old versions might have no activities, so we include the fields
        # for all activities in that case.
        activities = attributes.activities

    fields = get_all_fields(fields_outing, activities, field_list_type)
    return outing_schema.restrict(fields)


outing_schema_adaptor = make_schema_adaptor(
    adapt_outing_schema_for_activities, 'activities', 'fields'
)
outing_listing_schema_adaptor = make_schema_adaptor(
    adapt_outing_schema_for_activities, 'activities', 'listing'
)

outing_documents_config = GetDocumentsConfig(
    OUTING_TYPE,
    Outing,
    outing_schema,
    fields=fields_outing,
    adapt_schema=outing_listing_schema_adaptor,
    set_custom_fields=set_author,
    include_img_count=True,
)


# `associations.recent_outings` of routes and waypoints: the outing listing,
# plus the conditions (truncated), only there (c2corg/v6_api#2849)

RECENT_OUTING_CONDITIONS_MAX_LENGTH = 500


def truncate_text(text, max_length):
    """Truncate a text to `max_length` characters on a word boundary, with `…`.

    Return None for an empty text. The leading whitespace is kept: it is markdown
    (an indented code block, a nested list).
    """
    if text is None or not text.strip():
        return None
    text = text.rstrip()
    if len(text) <= max_length:
        return text

    truncated = text[:max_length]
    if not text[max_length].isspace():
        # cut before the word cut in the middle (if it is not the only one)
        last_space = next(
            (i for i in range(len(truncated) - 1, -1, -1) if truncated[i].isspace()),
            -1,
        )
        # not in the indentation, before the first word
        if last_space > 0 and truncated[:last_space].strip():
            truncated = truncated[:last_space]
    return truncated.rstrip() + '…'


def adapt_recent_outing_schema_for_activities(activities, field_list_type):
    """Get the listing schema of `adapt_outing_schema_for_activities` + conditions."""
    fields = get_all_fields(
        fields_outing, activities or attributes.activities, field_list_type
    )
    return outing_schema.restrict(fields | {'locales.conditions'})


recent_outing_schema_adaptor = make_schema_adaptor(
    adapt_recent_outing_schema_for_activities, 'activities', 'listing'
)


def truncate_recent_outing_conditions(outing):
    for locale in outing.get('locales') or []:
        locale['conditions'] = truncate_text(
            locale.get('conditions'), RECENT_OUTING_CONDITIONS_MAX_LENGTH
        )


recent_outing_documents_config = GetDocumentsConfig(
    OUTING_TYPE,
    Outing,
    outing_schema,
    clazz_locale=OutingLocale,
    listing_fields=get_all_fields(fields_outing, attributes.activities, 'listing')
    | {'locales.conditions'},
    adapt_schema=recent_outing_schema_adaptor,
    set_custom_fields=set_author,
    include_img_count=True,
    adapt_json=truncate_recent_outing_conditions,
    cache_key_type=f'{OUTING_TYPE}-recent',
)


# xreports


xreport_documents_config = GetDocumentsConfig(
    XREPORT_TYPE,
    Xreport,
    xreport_listing_schema,
    clazz_locale=XreportLocale,
    listing_fields=fields_xreport['listing'],
)


# route


def adapt_route_schema_for_activities(activities, field_list_type):
    """Get the schema for a set of activities.

    `field_list_type` should be either "fields" or "listing".
    """
    if not activities:
        # `activities` is a required field, so it should not be empty.
        # but old versions might have no activities, so we include the fields
        # for all activities in that case.
        activities = [a for a in attributes.activities if a != 'paragliding']

    fields = get_all_fields(fields_route, activities, field_list_type)
    return route_schema.restrict(fields)


route_schema_adaptor = make_schema_adaptor(
    adapt_route_schema_for_activities, 'activities', 'fields'
)
route_listing_schema_adaptor = make_schema_adaptor(
    adapt_route_schema_for_activities, 'activities', 'listing'
)

route_documents_config = GetDocumentsConfig(
    ROUTE_TYPE,
    Route,
    route_schema,
    clazz_locale=RouteLocale,
    fields=fields_route,
    adapt_schema=route_listing_schema_adaptor,
)


# topo map


topo_map_documents_config = GetDocumentsConfig(
    MAP_TYPE,
    TopoMap,
    topo_map_listing_schema,
    listing_fields=fields_topo_map['listing'],
)


# user profile


user_profile_documents_config = GetDocumentsConfig(
    USERPROFILE_TYPE,
    UserProfile,
    user_profile_listing_schema,
    listing_fields=fields_user_profile['listing'],
)


# waypoint


@cache
def adapt_waypoint_schema_for_type(waypoint_type, field_list_type):
    """Get the schema for a waypoint type.

    `field_list_type` should be either "fields" or "listing".
    """
    fields = fields_waypoint.get(waypoint_type, {}).get(field_list_type, [])

    schema = waypoint_schema.restrict(fields)

    return schema


waypoint_schema_adaptor = make_schema_adaptor(
    adapt_waypoint_schema_for_type, 'waypoint_type', 'fields'
)
waypoint_listing_schema_adaptor = make_schema_adaptor(
    adapt_waypoint_schema_for_type, 'waypoint_type', 'listing'
)


def set_hut_category(waypoints, lang):
    """Set what the huts offer (`hut_category`) on the waypoints of a listing."""
    for waypoint in waypoints:
        status = hut_category(waypoint)
        if status:
            waypoint.hut_category = status


waypoint_documents_config = GetDocumentsConfig(
    WAYPOINT_TYPE,
    Waypoint,
    waypoint_schema,
    clazz_locale=WaypointLocale,
    fields=fields_waypoint,
    adapt_schema=waypoint_listing_schema_adaptor,
    set_custom_fields=set_hut_category,
    load_fields=HUT_CATEGORY_FIELDS,
)

document_configs = {
    WAYPOINT_TYPE: waypoint_documents_config,
    ROUTE_TYPE: route_documents_config,
    OUTING_TYPE: outing_documents_config,
    IMAGE_TYPE: image_documents_config,
    AREA_TYPE: area_documents_config,
    BOOK_TYPE: book_documents_config,
    XREPORT_TYPE: xreport_documents_config,
    MAP_TYPE: topo_map_documents_config,
    ARTICLE_TYPE: article_documents_config,
    USERPROFILE_TYPE: user_profile_documents_config,
}
