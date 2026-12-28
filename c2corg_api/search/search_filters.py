import datetime
import json
import logging
import math
import re
import time
from functools import cache, partial
from pathlib import Path

from elasticsearch.dsl.query import (
    Bool,
    Exists,
    GeoBoundingBox,
    Range,
    Script,
    Term,
    Terms,
)
from pyproj import Transformer
from sqlalchemy import select

from c2corg_api.models import DBSession
from c2corg_api.models.article import ARTICLE_TYPE
from c2corg_api.models.association import Association
from c2corg_api.models.outing import OUTING_TYPE
from c2corg_api.models.route import ROUTE_TYPE
from c2corg_api.models.waypoint import WAYPOINT_TYPE, Waypoint
from c2corg_api.models.waypoint_stoparea import WaypointStoparea
from c2corg_api.search import (
    LEVEL_STRICT,
    SCORE_SORT,
    add_level_aggregations,
    context_possible,
    create_search,
    get_text_query,
    get_text_query_on_title,
    level_of_response,
    relaxation_possible,
    search_documents,
    search_preference,
)
from c2corg_api.search.mapping_types import (
    public_transport_param,
    reserved_query_fields,
)

log = logging.getLogger(__name__)

# the types of the fields a search may be sorted by: Elasticsearch sorts them
# from their doc values, not a text field (an error) or a script
_SORTABLE_TYPES = frozenset({'integer', 'long', 'date', 'boolean'})
# the waypoints reachable by public transport through their access waypoints:
# the types having the public transport box in the UI, with `access`
_TYPES_WITH_ACCESS = (
    'hut',
    'gite',
    'climbing_outdoor',
    'climbing_indoor',
    'paragliding_landing',
    'shelter',
    'bivouac',
    'camp_site',
)
_ES_MAPPINGS_DIR = Path(__file__).resolve().parent / 'es_mappings'


@cache
def sortable_fields(doc_type):
    """Return the fields of the index of a document type it may be sorted by."""
    # from the mapping actually applied to the index (see initializees)
    path = _ES_MAPPINGS_DIR / f'{doc_type}.json'
    properties = json.loads(path.read_text(encoding='utf-8'))['properties']
    return frozenset(
        name
        for name, field in properties.items()
        if field.get('type') in _SORTABLE_TYPES
    )


def get_sort_keys(sort, doc_type):
    """Return the keys of a `sort` parameter ("-elevation_max,id") to apply."""
    # The other ones are ignored, as the invalid filters: a field that
    # does not exist or is not sortable would be an error of Elasticsearch.
    # Each field once: there are no more keys than sortable fields.
    keys = []
    fields = set()
    for key in (sort or '').split(','):
        key = key.strip()
        field = key[1:] if key.startswith('-') else key
        if field in sortable_fields(doc_type) and field not in fields:
            fields.add(field)
            keys.append(key)
    return keys


def build_query(url_params, meta_params, doc_type, level=LEVEL_STRICT):
    """Create an ElasticSearch query from query parameters.

    `level` is how far the text search is relaxed, decided by the caller from
    the strict search (see `text_search_level`): this function asks nothing.
    """
    search_term = url_params.get('q', '').strip()
    limit = meta_params.get('limit')
    offset = meta_params.get('offset')

    search = create_search(doc_type)
    if search_term:
        search = search.query(
            get_text_query(search_term, doc_type, meta_params.get('lang'), level)
        ).params(preference=search_preference(search_term))

    search_model = search_documents[doc_type]
    for param in url_params:
        if param in reserved_query_fields:
            continue
        filter = create_filter(param, url_params.get(param), search_model)
        if filter:
            search = search.filter(filter)

    # only the document ids are needed, and the exact total (not capped at
    # 10000 hits)
    search = search.source(False).extra(from_=offset, size=limit, track_total_hits=True)

    if url_params.get('bbox'):
        bbox_filter = create_bbox_filter(url_params.get('bbox'))
        if bbox_filter:
            search = search.filter(bbox_filter)

    if doc_type in (ROUTE_TYPE, WAYPOINT_TYPE) and url_params.get(
        public_transport_param
    ) in ('true', 'True', '1'):
        search = search.filter(create_public_transport_filter(doc_type))

    sort_keys = get_sort_keys(url_params.get('sort'), doc_type)
    if sort_keys:
        search = search.sort(*sort_keys)
    elif search_term:
        # sort by relevance score. Many documents share a title and so a
        # score: the id breaks the ties, otherwise their order changes
        # between requests and paging skips or repeats documents.
        search = search.sort(*SCORE_SORT)
    else:
        if doc_type == OUTING_TYPE:
            search = search.sort(
                {'date_end': {'order': 'desc'}}, {'id': {'order': 'desc'}}
            )
        else:
            search = search.sort({'id': {'order': 'desc'}})

    log.debug(f'Search filter: {search.to_dict()}')

    return search


def text_search_level(url_params, doc_type):
    """Return how far the text search of the request is relaxed.

    It only depends on the text, not on the filters, the page or the map
    viewport: the listing, its pages and its map get the same answer, and a
    title that exists but is excluded by a filter is not searched more loosely.
    """
    search_term = url_params.get('q', '').strip()
    if not search_term or not (
        relaxation_possible(search_term) or context_possible(search_term, doc_type)
    ):
        return LEVEL_STRICT
    # the query of the listing: the text of the articles is searched too
    if doc_type == ARTICLE_TYPE:
        query = get_text_query(search_term, doc_type)
    else:
        query = get_text_query_on_title(search_term)
    search = (
        create_search(doc_type)
        .query(query)
        .params(preference=search_preference(search_term))
        .extra(size=0, track_total_hits=True)
    )
    response = add_level_aggregations(search, search_term, doc_type).execute()
    return level_of_response(search_term, doc_type, response)


def build_relaxed_query(url_params, meta_params, doc_type):
    """Create the query of a search, relaxed if the strict one finds nothing good."""
    level = text_search_level(url_params, doc_type)
    return build_query(url_params, meta_params, doc_type, level)


def _select_served_access_waypoints():
    # the stops are found when a waypoint is saved and by the script of the
    # public transports: the table is read at each search, never outdated
    return (
        select(WaypointStoparea.waypoint_id)
        .join(Waypoint, Waypoint.document_id == WaypointStoparea.waypoint_id)
        .where(Waypoint.waypoint_type == 'access')
        .distinct()
    )


def get_served_access_waypoint_ids():
    """Return the ids of the access waypoints near a public transport stop."""
    return sorted(DBSession.execute(_select_served_access_waypoints()).scalars())


def get_served_waypoint_ids():
    """Return the ids of the waypoints reachable by public transport.

    The access waypoints near a stop, and the huts, climbing sites... having
    one of them among their parents.
    """
    query = (
        select(Association.child_document_id)
        .join(Waypoint, Waypoint.document_id == Association.child_document_id)
        .where(
            Association.parent_document_id.in_(_select_served_access_waypoints()),
            Waypoint.waypoint_type.in_(_TYPES_WITH_ACCESS),
        )
        .distinct()
    )
    children_ids = DBSession.execute(query).scalars()
    return sorted({*get_served_access_waypoint_ids(), *children_ids})


def create_public_transport_filter(doc_type):
    """Create the filter of the documents reachable by public transport.

    Those having an access waypoint near a public transport stop, as the
    "Accessible by public transport" box of the routes and waypoints.
    """
    if doc_type == WAYPOINT_TYPE:
        return Terms(id=get_served_waypoint_ids())
    # the index of the routes has the ids of their waypoints
    return Terms(waypoints=get_served_access_waypoint_ids())


def create_filter(field_name, query_term, search_model):
    """Create an ES filter for a search tuple (field_name, query_term).

    Creates an ES filter for a search tuple (field_name, query_term), e.g.
    `('e', '1500,2500')` (which creates a range filter on the elevation field).
    """
    if field_name not in search_model.queryable_fields:
        return None
    if not query_term:
        return None

    field = search_model.queryable_fields.get(field_name)
    if hasattr(field, '_range') and field._range:
        return create_range_filter(field, query_term)
    elif hasattr(field, '_enum_range') and field._enum_range:
        return create_enum_range_filter(field, query_term)
    elif hasattr(field, '_enum_range_min_max') and field._enum_range_min_max:
        return create_enum_range_min_max_filter(field, query_term)
    elif hasattr(field, '_enum'):
        return create_term_filter(field, query_term)
    elif hasattr(field, '_is_bool') and field._is_bool:
        return create_boolean_filter(field, query_term)
    elif hasattr(field, '_is_id') and field._is_id:
        return create_id_filter(field, query_term)
    elif hasattr(field, '_date_range') and field._date_range:
        return create_date_range_filter(field, query_term)
    elif hasattr(field, '_period') and field._period:
        return create_period_filter(field, query_term)
    elif hasattr(field, '_date') and field._date:
        return create_date_filter(field, query_term)
    elif hasattr(field, '_integer_range') and field._integer_range:
        return create_number_range_filter(field, query_term)

    return None


def create_range_filter(field, query_term):
    """Create an ElasticSearch range filter.

    E.g. the call `create_range_filter(elevation_field, '1500,2500') creates
    the following filter:
        {'range': {'elevation': {'gte': 1500, 'lte': 2500}}}
    """
    query_terms = query_term.split(',')
    range_values = list(map(parse_num, query_terms))

    n = len(range_values)
    range_from = range_values[0] if n > 0 else None
    range_to = range_values[1] if n > 1 else None

    if range_from is None and range_to is None:
        return None

    range_params = {}
    if range_from is not None and not math.isnan(range_from):
        range_params['gte'] = range_from
    if range_to is not None and not math.isnan(range_to):
        range_params['lte'] = range_to

    kwargs = {field._name: range_params}
    return Range(**kwargs)


def create_enum_range_filter(field, query_term):
    """Create an ElasticSearch enum range filter.

    E.g. the call `create_enum_range_filter(quality, 'medium,great')
    creates the following filter:
        {'range': {'quality': {'gte': 2, 'lte': 4}}}
    """
    query_terms = query_term.split(',')
    map_enum = partial(map_enum_to_int, field._enum_mapper)
    range_values = list(map(map_enum, query_terms))

    n = len(range_values)
    range_from = range_values[0] if n > 0 else None
    range_to = range_values[1] if n > 1 else None

    if range_from is None and range_to is None:
        return None

    range_params = {}
    if range_from is not None:
        range_params['gte'] = range_from
    if range_to is not None:
        range_params['lte'] = range_to

    kwargs = {field._name: range_params}
    return Range(**kwargs)


def create_enum_range_min_max_filter(field, query_term):
    """Create an ElasticSearch combined enum range filter.

    For example the fields `climbing_rating_min` and `climbing_rating_max` are
    combined into a single search field. Searching for `crat=4c,6b` returns
    the waypoints where the min/max climbing ratings match the given range.
    """
    query_terms = query_term.split(',')
    map_enum = partial(map_enum_to_int, field._enum_mapper)
    range_values = list(map(map_enum, query_terms))
    range_values = [t for t in range_values if t is not None]

    n = len(range_values)
    if n != 2:
        return None

    kwargs_start = {field.field_min: {'gt': range_values[1]}}
    kwargs_end = {field.field_max: {'lt': range_values[0]}}
    return Bool(
        must_not=Bool(
            should=[
                Range(**kwargs_start),
                Range(**kwargs_end),
                Bool(
                    must_not=[
                        Exists(field=field.field_min),
                        Exists(field=field.field_max),
                    ]
                ),
            ]
        )
    )


def create_term_filter(field, query_term):
    """Create an ElasticSearch term/terms filter for an enum field."""
    query_terms = query_term.split(',')
    term_values = list(map(partial(parse_enum_value, field._enum), query_terms))
    term_values = [t for t in term_values if t is not None]

    if not term_values:
        return None
    elif len(term_values) == 1:
        kwargs = {field._name: term_values[0]}
        return Term(**kwargs)
    else:
        kwargs = {field._name: term_values}
        return Terms(**kwargs)


def create_boolean_filter(field, query_term):
    """Create an ElasticSearch term filter for a boolean field."""
    filter_value = None
    if query_term in ['true', 'True', '1']:
        filter_value = True
    elif query_term in ['false', 'False', '0']:
        filter_value = False

    if filter_value is None:
        return None
    else:
        kwargs = {field._name: filter_value}
        return Term(**kwargs)


def create_id_filter(field, query_term):
    """Create an ElasticSearch term filter for a field, that contains document ids."""
    query_terms = query_term.split(',')
    term_values = list(map(parse_num, query_terms))
    term_values = [t for t in term_values if t is not None]

    if not term_values:
        return None
    elif len(term_values) == 1:
        kwargs = {field._name: term_values[0]}
        return Term(**kwargs)
    else:
        kwargs = {field._name: term_values}
        return Terms(**kwargs)


def parse_open_date_range(query_term):
    """Parse a date range with one side left empty.

    `2016-01-01,` is from this date on, `,2016-01-03` up to this date.
    Returns a (start, end) tuple with None for the open side, or None when the
    query term is not such a range.
    """
    query_terms = [t.strip() for t in query_term.split(',')]
    if len(query_terms) != 2:
        return None

    start, end = query_terms
    if start and not end and parse_date(start):
        return start, None
    if end and not start and parse_date(end):
        return None, end
    return None


def create_date_range_filter(field, query_term):
    """Create an ElasticSearch date-range filter.

    This filter type is currently only used for Outing.date_start/date_end.

    Valid query terms are:
        2016-01-01
        2016-01-01,2016-01-01
        2016-01-01,2016-01-03
        2016-01-01,  (from this date on)
        ,2016-01-03  (up to this date)
    """
    open_range = parse_open_date_range(query_term)
    if open_range:
        start, end = open_range
        if start:
            # the outings which end on or after this date
            return Range(**{field.field_date_end: {'gte': start}})
        # the outings which start on or before this date
        return Range(**{field.field_date_start: {'lte': end}})

    query_terms = query_term.split(',')
    range_values = list(map(parse_date, query_terms))
    range_values = [t for t in range_values if t is not None]

    n = len(range_values)
    if n == 0:
        return None
    elif n == 1 or range_values[0] == range_values[1]:
        # single date
        kwargs_start = {field.field_date_start: {'lte': range_values[0]}}
        kwargs_end = {field.field_date_end: {'gte': range_values[0]}}
        return Bool(must=[Range(**kwargs_start), Range(**kwargs_end)])
    else:
        # date range
        kwargs_start = {field.field_date_start: {'gt': range_values[1]}}
        kwargs_end = {field.field_date_end: {'lt': range_values[0]}}
        return Bool(must_not=Bool(should=[Range(**kwargs_start), Range(**kwargs_end)]))


# The day of the year (0 for January 1st) of the start and of the end date of
# a document, as in a common year whatever their year, as `day_of_year` does.
# A period, as an outing, can go over the new year (December to February): its
# end is then before its start in the year.
PERIOD_SCRIPT = """
if (doc['{start}'].size() == 0 || doc['{end}'].size() == 0) {{ return false; }}
int[] first = new int[] {{0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334}};
int sm = doc['{start}'].value.getMonthValue();
int sd = doc['{start}'].value.getDayOfMonth();
int em = doc['{end}'].value.getMonthValue();
int ed = doc['{end}'].value.getDayOfMonth();
if (sm == 2 && sd > 28) {{ sd = 28; }}
if (em == 2 && ed > 28) {{ ed = 28; }}
int start = first[sm - 1] + sd - 1;
int end = first[em - 1] + ed - 1;
int min = params.min;
int max = params.max;
if (start > end && min > max) {{ return true; }}
if (start > end || min > max) {{ return end >= min || start <= max; }}
return end >= min && start <= max;
"""


def create_period_filter(field, query_term):
    """Create an ElasticSearch period filter.

    This filter type is currently only used for Outing.date_start/date_end.

    Valid query terms are:
        2022-01-01,2022-01-01
        2022-01-01,2022-01-03
        2022-12-15,2023-02-15  (over the new year)
        2022-07-01,  (from this day to the end of the year)
        ,2022-03-31  (from the start of the year to this day)
    Search will ignore the year.
    """
    open_range = parse_open_date_range(query_term)
    if open_range:
        range_values = list(open_range)
    else:
        query_terms = query_term.split(',')
        range_values = list(map(parse_date, query_terms))
        range_values = [t for t in range_values if t is not None]

    if len(range_values) != 2:
        return None
    start, end = range_values

    try:
        min_value = day_of_year(start) if start else 0
        max_value = day_of_year(end) if end else 364
    except ValueError:
        # shaped as a date, but not in the calendar: 2026-02-30
        return None

    return Script(
        script={
            'source': PERIOD_SCRIPT.format(
                start=field.field_date_start, end=field.field_date_end
            ),
            'lang': 'painless',
            'params': {'min': min_value, 'max': max_value},
        }
    )


def day_of_year(date):
    """Return the day of the year of a date, 0 for January 1st.

    As in a common year, whatever the year of the date: February 29th is the
    28th.
    """
    parsed = time.strptime(date, '%Y-%m-%d')
    month = parsed.tm_mon
    day = min(parsed.tm_mday, 28) if month == 2 else parsed.tm_mday
    return datetime.date(2001, month, day).timetuple().tm_yday - 1


def create_date_filter(field, query_term):
    """Create an ElasticSearch date-range filter for a single field.

    This filter type is currently only used for Image.date_time

    Valid query terms are:
        2016-01-01
        2016-01-01,2016-01-01
        2016-01-01,2016-01-03
        2016-01-01,  (from this date on)
        ,2016-01-03  (up to this date)
    """
    open_range = parse_open_date_range(query_term)
    if open_range:
        start, end = open_range
        bound = {'gte': start} if start else {'lte': end}
        return Range(**{field._field_date: bound})

    query_terms = query_term.split(',')
    range_values = list(map(parse_date, query_terms))
    range_values = [t for t in range_values if t is not None]

    n = len(range_values)
    if n == 0:
        return None
    elif n == 1:
        range_values.append(range_values[0])

    kwargs = {field._field_date: {'gte': range_values[0], 'lte': range_values[1]}}
    return Range(**kwargs)


def create_number_range_filter(field, query_term):
    """Create an ElasticSearch number range filter.

    Used for `elevation_min`/`elevation_max` for routes.
    """
    query_terms = query_term.split(',')
    range_values = list(map(parse_num, query_terms))
    range_values = [t for t in range_values if t is not None]

    n = len(range_values)
    if n != 2:
        return None

    kwargs_start = {field.field_min: {'gt': range_values[1]}}
    kwargs_end = {field.field_max: {'lt': range_values[0]}}
    return Bool(
        must_not=Bool(
            should=[
                Range(**kwargs_start),
                Range(**kwargs_end),
                Bool(
                    must_not=[
                        Exists(field=field.field_min),
                        Exists(field=field.field_max),
                    ]
                ),
            ]
        )
    )


def create_bbox_filter(query_term):
    query_terms = query_term.split(',')
    bbox3857 = list(map(parse_num, query_terms))
    # a 0 is a coordinate (the Greenwich meridian is x = 0), not a missing one
    if len(bbox3857) != 4 or any(value is None for value in bbox3857):
        return None

    # transform the bbox from 3857 to 4326
    xmin, ymin = transformer.transform(bbox3857[0], bbox3857[1])
    xmax, ymax = transformer.transform(bbox3857[2], bbox3857[3])

    if xmin == xmax or ymin == ymax:
        return None

    return GeoBoundingBox(
        geom={'left': xmin, 'bottom': ymin, 'right': xmax, 'top': ymax}
    )


# A function to transform from 3857 to 4326.
transformer = Transformer.from_crs('epsg:3857', 'epsg:4326', always_xy=True)


def map_enum_to_int(enum_mapper, s):
    """Map an enum value to an integer using an `enum_mapper`.

    Maps an enum value to an integer using an `enum_mapper` (one of the
    objects in `c2corg_api.models.common.sortable_search_attributes`.
    """
    if s in enum_mapper:
        return enum_mapper[s]
    else:
        return None


def parse_num(s):
    try:
        try:
            return int(s)
        except ValueError:
            val = float(s)
            if math.isnan(val):
                return None
            return val
    except ValueError:
        return None


def parse_float(s):
    try:
        return float(s)
    except ValueError:
        return None


def parse_enum_value(valid_values, s):
    if s in valid_values:
        return s
    else:
        return None


DATE_REGEX = re.compile('^(?:[0-9]{2})?[0-9]{2}-[0-3]?[0-9]-[0-3]?[0-9]$')


def parse_date(s):
    if DATE_REGEX.match(s):
        return s
    else:
        return None
