"""The outings of the partner sites, merged with those of c2c."""
# `GET /partner-outings` lists the rows of guidebook.partner_outings (harvested)
# and the outings of the topoguide (read at query time, never copied) in one
# `UNION ALL`, so that the order, the paging and the total are those of the
# union. The SQL is plain PostgreSQL 9.6 (`array_position` is from 9.5).
# Every value reaches the SQL as a bound parameter, array literals included
# (`'{1,2}'` cast by the query): the filters are validated first.

import datetime
import json
import math

from sqlalchemy import text

from c2corg_api import caching
from c2corg_api.caching import cache_partner_outings, get_or_create
from c2corg_api.models.common import attributes
from c2corg_api.models.partner_outing import WAYPOINT_ROLES
from c2corg_api.partners.sources import REGISTRY, SOURCE_NAMES
from c2corg_api.views.document_schemas import (
    RECENT_OUTING_CONDITIONS_MAX_LENGTH,
    truncate_text,
)

C2C = 'c2c'

# name and url of the credit of the sites: the partners come from their
# adapters (one source of truth), c2c is ours
C2C_SITE = ('camptocamp.org', 'https://www.camptocamp.org')
SITES = {
    C2C: C2C_SITE,
    **{name: (cls.site_name, cls.site_url) for name, cls in REGISTRY.items()},
}

# the window of the listing, in days, when `date` is not given; the longest
# window a request may ask for
DEFAULT_DAYS = 14
MAX_SPAN_DAYS = 31
# with `w`, `for_route` or `for_waypoint` (the page of a waypoint shows its
# history): the window is still DEFAULT_DAYS by default
MAX_SPAN_DAYS_WAYPOINT = 366

DEFAULT_LIMIT = 100
MAX_LIMIT = 300

CACHE_EXPIRATION = 120

# steep skiing: a ski rating from 4.1, or a global rating (Labande) from D-
STEEP_SKI_RATINGS = attributes.ski_ratings[attributes.ski_ratings.index('4.1') :]
STEEP_GLOBAL_RATINGS = attributes.global_ratings[
    attributes.global_ratings.index('D-') :
]

_TRUE = ('true', '1')
_FALSE = ('false', '0')


class InvalidParam(Exception):
    """A query parameter is not valid: the name of the parameter.

    `description` is what the error says (`invalid <name>` by default).
    """

    def __init__(self, name, description=None):
        super().__init__(name)
        self.name = name
        self.description = description or f'invalid {name}'


def today():
    """Return the day the default window ends on (a function: tests set it)."""
    return datetime.datetime.now(datetime.UTC).date()


# parameters


def _tokens(name, value):
    tokens = [token.strip() for token in value.split(',')]
    if not all(tokens):
        raise InvalidParam(name)
    return tokens


def _a(value):
    try:
        ids = sorted({int(token) for token in _tokens('a', value)})
    except ValueError:
        raise InvalidParam('a') from None
    if any(i < 0 for i in ids):
        raise InvalidParam('a')
    return ids


def _bbox(value):
    tokens = _tokens('bbox', value)
    try:
        bbox = [float(token) for token in tokens]
    except ValueError:
        raise InvalidParam('bbox') from None
    if len(bbox) != 4 or not all(math.isfinite(v) for v in bbox):
        raise InvalidParam('bbox')
    xmin, ymin, xmax, ymax = bbox
    if xmin > xmax or ymin > ymax:
        raise InvalidParam('bbox')
    return bbox


def _day(value):
    try:
        return datetime.date.fromisoformat(value.strip())
    except ValueError:
        raise InvalidParam('date') from None


def _date(value):
    parts = value.split(',')
    if len(parts) > 2:
        raise InvalidParam('date')
    start = _day(parts[0])
    end = _day(parts[1]) if len(parts) == 2 else start
    if end < start:
        raise InvalidParam('date')
    return start, end


def _act(value):
    activities = sorted(set(_tokens('act', value)))
    if not set(activities) <= set(attributes.activities):
        raise InvalidParam('act')
    return activities


def _trat(value):
    parts = [part.strip() for part in value.split(',')]
    if len(parts) != 2 or not any(parts):
        raise InvalidParam('trat')
    if any(part and part not in attributes.ski_ratings for part in parts):
        raise InvalidParam('trat')
    low, high = parts
    ratings = attributes.ski_ratings
    if low and high and ratings.index(low) > ratings.index(high):
        raise InvalidParam('trat')
    return low or None, high or None


def _bool(name):
    def parse(value):
        value = value.strip().lower()
        if value in _TRUE:
            return True
        if value in _FALSE:
            return False
        raise InvalidParam(name)

    return parse


def _sources(value):
    sources = sorted(set(_tokens('sources', value)))
    if not set(sources) <= {*SOURCE_NAMES, C2C}:
        raise InvalidParam('sources')
    return sources


def _lang(value):
    if value not in attributes.default_langs:
        raise InvalidParam('pl')
    return value


def _limit(value):
    try:
        limit = int(value)
    except ValueError:
        raise InvalidParam('limit') from None
    if not 1 <= limit <= MAX_LIMIT:
        raise InvalidParam('limit')
    return limit


def _offset(value):
    try:
        offset = int(value)
    except ValueError:
        raise InvalidParam('offset') from None
    if offset < 0:
        raise InvalidParam('offset')
    return offset


def _id(name):
    def parse(value):
        try:
            document_id = int(value)
        except ValueError:
            raise InvalidParam(name) from None
        if document_id < 1:
            raise InvalidParam(name)
        return document_id

    return parse


_PARSERS = {
    'a': _a,
    'bbox': _bbox,
    'date': _date,
    'act': _act,
    'trat': _trat,
    'steep': _bool('steep'),
    'sources': _sources,
    # the c2c waypoint of the outings
    'w': _id('w'),
    'pl': _lang,
    'limit': _limit,
    'offset': _offset,
}


# the c2c route or waypoint the outings are labelled for (`relation`): not in
# `_PARSERS`, the parameters are only there when given (the cache keys of the
# listings without a reference stay what they were)
_REFERENCES = {
    'for_route': _id('for_route'),
    'for_waypoint': _id('for_waypoint'),
}


def parse_params(raw):
    """Return the normalised parameters of a listing, or raise `InvalidParam`.

    `raw` maps the names to the strings of the query (or None, or empty, for
    the parameters not given). The result has every one: None when a filter is
    not given, but `for_route` and `for_waypoint` (not both), which are only
    there when given.
    """
    params = {}
    for name in _PARSERS:
        value = raw.get(name)
        params[name] = _PARSERS[name](value) if value not in (None, '') else None
    for name, parse in _REFERENCES.items():
        value = raw.get(name)
        if value not in (None, ''):
            params[name] = parse(value)
    if len(params.keys() & _REFERENCES.keys()) == 2:
        raise InvalidParam(
            'for_waypoint', 'for_route and for_waypoint cannot be used together'
        )
    if params['date'] is None:
        end = today()
        params['date'] = (end - datetime.timedelta(days=DEFAULT_DAYS - 1), end)
    start, end = params['date']
    limit = (
        MAX_SPAN_DAYS_WAYPOINT
        if params['w'] or params.keys() & _REFERENCES.keys()
        else MAX_SPAN_DAYS
    )
    if (end - start).days > limit:
        raise InvalidParam('date')
    if params['limit'] is None:
        params['limit'] = DEFAULT_LIMIT
    if params['offset'] is None:
        params['offset'] = 0
    return params


def cache_key(params, kind='outings'):
    """Return the cache key of a listing: the cache version, the parameters."""
    return '{}-{}-{}'.format(
        caching.CACHE_VERSION,
        kind,
        json.dumps(params, sort_keys=True, default=str, separators=(',', ':')),
    )


# SQL


def _array(values):
    # an array literal, for a bound parameter cast by the query
    return '{' + ','.join(str(v) for v in values) + '}'


# What a listing with a reference (`for_route`, `for_waypoint`) adds to the SQL,
# all bound by `_query_page`: the ids of the waypoints of the reference
# (`ref_w_ids`, merged ones included) and, for a route, of the route
# (`ref_r_ids`); the ids of the partner outings of the date range linked to the
# waypoints (`ref_summit_outings`) or naming a partner route that is the route
# (`ref_route_outings`), and both together (`ref_outings`)
#
# The relations are numbered to be sorted: the useful ones first
RELATIONS = ('route', 'summit', 'nearby')


def _partner_side(params, binds, relation=False):
    where = ['p.date BETWEEN :start AND :end']
    # what the listing selects by position, area or waypoint: with a reference
    # the partner outings of the reference are selected too (`or`), see below
    selection = []
    if params['a']:
        binds['a'] = _array(params['a'])
        selection.append('p.area_ids && CAST(:a AS integer[])')
    if params['bbox']:
        selection.append('p.geom && ST_MakeEnvelope(:xmin, :ymin, :xmax, :ymax, 3857)')
    if params['act']:
        where.append('p.activities && CAST(:act AS guidebook.activity_type[])')
    if params['trat']:
        low, high = params['trat']
        ratings = attributes.ski_ratings
        # the intervals overlap: min <= qmax and max >= qmin. The comparisons
        # use lists of ratings, never the order of the enum. A NULL (no
        # rating) matches no list: such rows are left out.
        if high:
            binds['trat_below'] = _array(ratings[: ratings.index(high) + 1])
            where.append(
                'p.ski_rating_min = ANY(CAST(:trat_below AS guidebook.ski_rating[]))'
            )
        if low:
            binds['trat_above'] = _array(ratings[ratings.index(low) :])
            where.append(
                'p.ski_rating_max = ANY(CAST(:trat_above AS guidebook.ski_rating[]))'
            )
    if params['steep'] is not None:
        binds['steep'] = params['steep']
        where.append('p.steep = :steep')
    if params['sources']:
        partners = [s for s in params['sources'] if s != C2C]
        binds['sources'] = _array(partners)
        where.append('p.source = ANY(CAST(:sources AS text[]))')
    if params['w']:
        # the links of any role (summit, start...), see jobs/partner_waypoints.py;
        # `w_ids` has the waypoint and the ones merged into it, so the index
        # of the links by waypoint is used
        selection.append(
            'EXISTS (SELECT 1 FROM guidebook.partner_outing_waypoints pw'
            ' WHERE pw.outing_id = p.id'
            ' AND pw.document_id = ANY(CAST(:w_ids AS integer[])))'
        )
    if not relation:
        where += selection
        extra = ''
    else:
        # the selection of the listing, or an outing of the reference wherever
        # it is (a long route can leave the bbox): `id = ANY` is as indexable
        # as the bbox, so the plan can combine them. The other conditions
        # (date, act, sources...) apply to both. Without a selection (no
        # `bbox`, `a` nor `w`) the outings of the reference are the answer
        if selection:
            where.append(
                '(('
                + ' AND '.join(selection)
                + ') OR p.id = ANY(CAST(:ref_outings AS integer[])))'
            )
        else:
            where.append('p.id = ANY(CAST(:ref_outings AS integer[]))')
        extra = (
            ', CASE WHEN p.id = ANY(CAST(:ref_route_outings AS integer[])) THEN 0'
            ' WHEN p.id = ANY(CAST(:ref_summit_outings AS integer[])) THEN 1'
            ' ELSE 2 END AS rel'
        )
    return f"""
        SELECT p.source AS source, p.id AS row_id,
               p.external_id AS external_id, NULL::integer AS document_id,
               p.url AS url, p.title AS title, p.lang::text AS lang,
               p.date AS date, p.date AS date_start, p.author AS author,
               p.activities::text[] AS activities,
               p.source_activity AS source_activity,
               p.ski_rating_min::text AS ski_rating_min,
               p.ski_rating_max::text AS ski_rating_max,
               p.rating_raw AS rating_raw, p.rating_system AS rating_system,
               p.steep AS steep, p.elevation_max::integer AS elevation_max,
               p.height_diff_up::integer AS height_diff_up,
               p.orientations::text[] AS orientations, p.snow AS snow,
               p.gpx_url AS gpx_url, p.routes AS partner_routes,
               EXISTS (SELECT 1 FROM guidebook.partner_tracks t
                       WHERE t.source = p.source
                         AND t.external_id = p.external_id
                         AND t.geom IS NOT NULL
                         AND t.gpx_url = p.gpx_url) AS has_track,
               p.region AS region, p.geom AS geom,
               p.geom_quality AS geom_quality, p.area_ids AS area_ids{extra}
        FROM guidebook.partner_outings p
        WHERE {' AND '.join(where)}"""  # nosec B608 (constant SQL, values bound)


# the waypoints asked for, each as the one it was merged into (`redirects_to`),
# with every id merged into it: the links and the routes of a merged waypoint
# may hold either id. `(target, id)` pairs, the target itself included. The
# first CTE reads the primary key of the documents, the join the partial index
# of `redirects_to`
RESOLVE_SQL = """
    WITH base AS (
        SELECT DISTINCT COALESCE(d.redirects_to, d.document_id) AS target
        FROM guidebook.documents d
        WHERE d.document_id = ANY(CAST(:ids AS integer[])))
    SELECT b.target AS target, b.target AS document_id FROM base b
    UNION
    SELECT b.target, d.document_id FROM base b
        JOIN guidebook.documents d ON d.redirects_to = b.target"""


def _resolve(session, document_ids):
    """Return {waypoint: [ids]}: each one as what it was merged into, and the ids.

    The ids are the waypoint itself and every id merged into it, sorted. A
    document that does not exist is not in the answer. Resolved once, so that
    the filters on the ids are plain `= ANY` on indexed columns.
    """
    if not document_ids:
        return {}
    rows = session.execute(
        text(RESOLVE_SQL), {'ids': _array(sorted(document_ids))}
    ).all()
    resolved = {}
    for target, document_id in rows:
        resolved.setdefault(target, set()).add(document_id)
    return {target: sorted(ids) for target, ids in resolved.items()}


def _c2c_routes_of_waypoints(w_ids):
    """Return the condition `o` is an outing of a route of the waypoints `w_ids`.

    `w_ids` is the name of the bound array: the routes whose main waypoint is
    one of them, or that are associated to one of them.
    """
    return (
        'EXISTS (SELECT 1 FROM guidebook.associations ar'
        ' JOIN guidebook.routes r ON r.document_id = ar.parent_document_id'
        " WHERE ar.parent_document_type = 'r' AND ar.child_document_type = 'o'"
        ' AND ar.child_document_id = o.document_id'
        f' AND (r.main_waypoint_id = ANY(CAST(:{w_ids} AS integer[])) OR EXISTS ('
        'SELECT 1 FROM guidebook.associations aw'
        " WHERE aw.parent_document_type = 'w' AND aw.child_document_type = 'r'"
        f' AND aw.parent_document_id = ANY(CAST(:{w_ids} AS integer[]))'
        ' AND aw.child_document_id = r.document_id)))'
    )


# a c2c outing of the reference: of the route (`for_route`), or of a route of a
# waypoint of the reference (its main waypoint, or associated to it)
_C2C_ROUTE = (
    'EXISTS (SELECT 1 FROM guidebook.associations ar'
    " WHERE ar.parent_document_type = 'r' AND ar.child_document_type = 'o'"
    ' AND ar.child_document_id = o.document_id'
    ' AND ar.parent_document_id = ANY(CAST(:ref_r_ids AS integer[])))'
)
# (an outing is never associated to a waypoint itself: only through its routes)
_C2C_SUMMIT = _c2c_routes_of_waypoints('ref_w_ids')


def _c2c_side(params, binds, relation=False):
    where = ['d.redirects_to IS NULL', "d.quality <> 'empty'"]
    where.append('o.date_end BETWEEN :start AND :end')
    if params['a']:
        binds['a'] = _array(params['a'])
        where.append(
            'EXISTS (SELECT 1 FROM guidebook.area_associations aa'
            ' WHERE aa.document_id = o.document_id'
            ' AND aa.area_id = ANY(CAST(:a AS integer[])))'
        )
    if params['bbox']:
        where.append('g.geom && ST_MakeEnvelope(:xmin, :ymin, :xmax, :ymax, 3857)')
    if params['act']:
        where.append('o.activities && CAST(:act AS guidebook.activity_type[])')
    if params['trat']:
        low, high = params['trat']
        ratings = attributes.ski_ratings
        first = ratings.index(low) if low else 0
        last = ratings.index(high) if high else len(ratings) - 1
        binds['trat'] = _array(ratings[first : last + 1])
        where.append('o.ski_rating = ANY(CAST(:trat AS guidebook.ski_rating[]))')
    if params['w']:
        # the outings of the routes of the waypoint: its main waypoint, or an
        # association of the waypoint to the route
        where.append(_c2c_routes_of_waypoints('w_ids'))
    binds['steep_ski'] = _array(STEEP_SKI_RATINGS)
    binds['steep_global'] = _array(STEEP_GLOBAL_RATINGS)
    steep = (
        'COALESCE(o.ski_rating = ANY(CAST(:steep_ski AS guidebook.ski_rating[]))'
        ' OR o.labande_global_rating'
        ' = ANY(CAST(:steep_global AS guidebook.global_rating[])), false)'
    )
    if params['steep'] is not None:
        where.append(steep if params['steep'] else f'NOT {steep}')
    extra = ''
    if relation:
        extra = (
            f', CASE WHEN {_C2C_ROUTE} THEN 0 WHEN {_C2C_SUMMIT} THEN 1 ELSE 2'
            ' END AS rel'
        )
    # the c2c outings have no url (the UI routes to the outing); their title,
    # author and areas are read for the page only
    return f"""
        SELECT 'c2c'::text AS source, o.document_id AS row_id,
               o.document_id::text AS external_id,
               o.document_id AS document_id, NULL::text AS url,
               NULL::text AS title, NULL::text AS lang,
               o.date_end AS date, o.date_start AS date_start,
               NULL::text AS author, o.activities::text[] AS activities,
               NULL::text AS source_activity,
               o.ski_rating::text AS ski_rating_min,
               o.ski_rating::text AS ski_rating_max,
               o.ski_rating::text AS rating_raw,
               CASE WHEN o.ski_rating IS NOT NULL THEN 'c2c_ski' END
                   AS rating_system,
               {steep} AS steep, o.elevation_max::integer AS elevation_max,
               o.height_diff_up::integer AS height_diff_up,
               NULL::text[] AS orientations, NULL::jsonb AS snow,
               NULL::text AS gpx_url, NULL::jsonb AS partner_routes,
               false AS has_track,
               NULL::text AS region, g.geom AS geom,
               CASE WHEN g.geom IS NOT NULL THEN 'start' ELSE 'none' END
                   AS geom_quality, NULL::integer[] AS area_ids{extra}
        FROM guidebook.outings o
        JOIN guidebook.documents d ON d.document_id = o.document_id
        LEFT JOIN guidebook.documents_geometries g
            ON g.document_id = o.document_id
        WHERE {' AND '.join(where)}"""  # nosec B608 (constant SQL, values bound)


def _union(params, binds, relation=False):
    start, end = params['date']
    binds.update(start=start, end=end)
    if params['bbox']:
        binds.update(zip(('xmin', 'ymin', 'xmax', 'ymax'), params['bbox'], strict=True))
    if params['act']:
        binds['act'] = _array(params['act'])
    sources = params['sources']
    sides = []
    if sources is None or any(s != C2C for s in sources):
        sides.append(_partner_side(params, binds, relation))
    # with a reference and no selection only the partner outings of the
    # reference are listed: the c2c outings are selected by the selection alone
    selected = params['a'] or params['bbox'] or params['w']
    if (sources is None or C2C in sources) and (selected or not relation):
        sides.append(_c2c_side(params, binds, relation))
    return ' UNION ALL '.join(f'({side})' for side in sides)


_ORDER = 'date DESC, source, row_id'
# with a reference: the relation first, so that the outings of the route or the
# summit are on the first pages, whatever their date
_RELATION_ORDER = f'rel, {_ORDER}'

# the partner outings of the date range that are linked to the waypoints, in one
# of the roles `:roles`: the index of the links by waypoint, then the primary
# key of the outings
_LINKED_OUTINGS_SQL = """
    SELECT DISTINCT pw.outing_id
    FROM guidebook.partner_outing_waypoints pw
    JOIN guidebook.partner_outings p ON p.id = pw.outing_id
    WHERE pw.document_id = ANY(CAST(:w_ids AS integer[]))
      AND pw.role = ANY(CAST(:roles AS text[]))
      AND p.date BETWEEN :start AND :end"""


def _route_outings_query(matches):
    """Return `(sql, binds)` for the outings that name one of the partner routes.

    `matches` are the `(source, route id)` pairs (few: see
    `partner_routes.MAX_MATCHED_ROUTES`). The date range first, then one
    `source = ... AND routes @> '[{"id": ...}]'` per pair, as GET /partner-routes
    reads the `routes` of the outings: the containment of `[{"id": ...}]`.
    """
    binds = {}
    alternatives = []
    for n, (source, route_id) in enumerate(sorted(matches)):
        binds[f'src{n}'] = source
        binds[f'route{n}'] = json.dumps([{'id': route_id}])
        alternatives.append(
            f'(p.source = :src{n} AND p.routes @> CAST(:route{n} AS jsonb))'
        )
    sql = f"""
        SELECT p.id
        FROM guidebook.partner_outings p
        WHERE p.date BETWEEN :start AND :end
          AND ({' OR '.join(alternatives)})"""  # nosec B608 (constant SQL)
    return sql, binds


def _reference_outings(session, params, reference):
    """Return `(summit outing ids, route outing ids)` of the partner outings.

    Those of the date range linked to the waypoints of the reference, and those
    that name a partner route that is the route of the reference (the routes
    are matched by `partner_routes.resolve_reference`). The links count in any
    role for a waypoint (the page is about it), but only as a `summit` for a
    route: its associated waypoints include parkings and huts, where outings
    that never went to the route start from. Both queries read the date range
    only: the other filters apply to the listing.
    """
    start, end = params['date']
    linked, named = [], []
    if reference.waypoint_ids:
        roles = WAYPOINT_ROLES if reference.kind == 'waypoint' else ('summit',)
        linked = session.execute(
            text(_LINKED_OUTINGS_SQL),
            {
                'w_ids': _array(reference.waypoint_ids),
                'roles': _array(roles),
                'start': start,
                'end': end,
            },
        ).scalars()
        linked = sorted(linked)
    if reference.matches:
        sql, binds = _route_outings_query(reference.matches)
        named = sorted(
            session.execute(text(sql), {**binds, 'start': start, 'end': end}).scalars()
        )
    return linked, named


def _query_page(session, params, reference=None):
    binds = {}
    if params['w']:
        resolved = _resolve(session, [params['w']])
        binds['w_ids'] = _array(sorted(i for ids in resolved.values() for i in ids))
    order = _ORDER
    if reference is not None:
        linked, named = _reference_outings(session, params, reference)
        binds.update(
            ref_w_ids=_array(reference.waypoint_ids),
            ref_r_ids=_array(reference.route_ids),
            ref_summit_outings=_array(linked),
            ref_route_outings=_array(named),
            ref_outings=_array(sorted({*linked, *named})),
        )
        order = _RELATION_ORDER
    union = _union(params, binds, reference is not None)
    if not union:
        # a reference, no selection, and only c2c asked for
        return 0, []
    total = session.execute(
        text(f'SELECT count(*) FROM ({union}) u'),  # nosec B608 (constant SQL)
        binds,
    ).scalar_one()
    binds.update(limit=params['limit'], offset=params['offset'])
    rows = session.execute(
        text(
            f"""
            SELECT page.*, ST_AsGeoJSON(page.geom, 1, 0) AS geojson
            FROM (SELECT * FROM ({union}) u ORDER BY {order}
                  LIMIT :limit OFFSET :offset) page
            ORDER BY {order}"""  # nosec B608 (constant SQL, values bound)
        ),
        binds,
    ).mappings()
    return total, [dict(row) for row in rows]


def _lang_priority(pl):
    langs = [pl] if pl else []
    return _array(langs + attributes.langs_priority)


def _best_locales(session, document_ids, pl):
    """Return {document_id: (lang, title, conditions)} of the c2c outings.

    `pl` first, then the usual order. The conditions of that locale are
    truncated as in the recent outings of the routes (`truncate_text`), None
    when empty.
    """
    if not document_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT DISTINCT ON (l.document_id) l.document_id, l.lang, l.title,
                   ol.conditions
            FROM guidebook.documents_locales l
            LEFT JOIN guidebook.outings_locales ol ON ol.id = l.id
            WHERE l.document_id = ANY(CAST(:ids AS integer[]))
            ORDER BY l.document_id,
                     array_position(CAST(:priority AS text[]), l.lang::text)
                         NULLS LAST,
                     l.lang"""
        ),
        {'ids': _array(document_ids), 'priority': _lang_priority(pl)},
    )
    return {
        row.document_id: (
            row.lang,
            row.title,
            truncate_text(row.conditions, RECENT_OUTING_CONDITIONS_MAX_LENGTH),
        )
        for row in rows
    }


def _authors(session, document_ids):
    """Return {outing id: (user id, name)} of the first user of each outing."""
    if not document_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT DISTINCT ON (a.child_document_id)
                   a.child_document_id AS outing_id, u.id AS user_id, u.name
            FROM guidebook.associations a
            JOIN users."user" u ON u.id = a.parent_document_id
            WHERE a.parent_document_type = 'u'
              AND a.child_document_type = 'o'
              AND a.child_document_id = ANY(CAST(:ids AS integer[]))
            ORDER BY a.child_document_id, a.parent_document_id"""
        ),
        {'ids': _array(document_ids)},
    )
    return {row.outing_id: (row.user_id, row.name) for row in rows}


def _outing_areas(session, document_ids):
    """Return {outing id: [area ids]} from the associations of the areas."""
    if not document_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT aa.document_id, aa.area_id
            FROM guidebook.area_associations aa
            WHERE aa.document_id = ANY(CAST(:ids AS integer[]))"""
        ),
        {'ids': _array(document_ids)},
    )
    areas = {}
    for row in rows:
        areas.setdefault(row.document_id, []).append(row.area_id)
    return areas


def _area_titles(session, area_ids, pl):
    """Return {area id: {document_id, area_type, title}} in the best locale."""
    if not area_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT DISTINCT ON (a.document_id)
                   a.document_id, a.area_type::text AS area_type, l.title
            FROM guidebook.areas a
            JOIN guidebook.documents d ON d.document_id = a.document_id
            JOIN guidebook.documents_locales l
                ON l.document_id = a.document_id
            WHERE a.document_id = ANY(CAST(:ids AS integer[]))
              AND d.redirects_to IS NULL
            ORDER BY a.document_id,
                     array_position(CAST(:priority AS text[]), l.lang::text)
                         NULLS LAST,
                     l.lang"""
        ),
        {'ids': _array(sorted(area_ids)), 'priority': _lang_priority(pl)},
    )
    return {
        row.document_id: {
            'document_id': row.document_id,
            'area_type': row.area_type,
            'title': row.title,
        }
        for row in rows
    }


def _ref(source, external_id, url, title):
    """Return a route reference: the same shape for a partner route and c2c's."""
    return {
        'id': f'{source}:{external_id}',
        'source': source,
        'url': url,
        'title': title,
    }


def _partner_routes(row):
    """Return the route references of a partner outing, the main one first.

    They are the routes the outing itself stored (`partner_outings.routes`):
    each outing has its own copy, a route is no row of its own. The `url` is
    the stored one, else the one the adapter builds from the id (`route_url`,
    no request), else null.
    """
    build = getattr(REGISTRY.get(row['source']), 'route_url', lambda _id: None)
    return [
        _ref(
            row['source'],
            r['id'],
            r.get('url') or build(r['id']),
            r.get('title'),
        )
        for r in row['partner_routes'] or []
        if isinstance(r, dict) and r.get('id')
    ]


def _partner_waypoints(session, row_ids):
    """Return {partner outing row id: [{document_id, role, position}]}.

    The c2c waypoints the outing was linked to (`partner_outing_waypoints`), the
    summits first (the order of `WAYPOINT_ROLES`), then by position. A waypoint
    that has been merged into another since (`redirects_to`) is served as that
    one, once per role (the lowest position of the two).
    """
    if not row_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT pw.outing_id,
                   COALESCE(d.redirects_to, pw.document_id) AS document_id,
                   pw.role, MIN(pw.position) AS position
            FROM guidebook.partner_outing_waypoints pw
            JOIN guidebook.documents d ON d.document_id = pw.document_id
            WHERE pw.outing_id = ANY(CAST(:ids AS integer[]))
            GROUP BY pw.outing_id, COALESCE(d.redirects_to, pw.document_id), pw.role
            ORDER BY pw.outing_id,
                     array_position(CAST(:roles AS text[]), pw.role),
                     MIN(pw.position),
                     COALESCE(d.redirects_to, pw.document_id)"""
        ),
        {'ids': _array(row_ids), 'roles': _array(WAYPOINT_ROLES)},
    )
    waypoints = {}
    for row in rows:
        waypoints.setdefault(row.outing_id, []).append(
            {'document_id': row.document_id, 'role': row.role, 'position': row.position}
        )
    return waypoints


def _c2c_routes(session, document_ids, pl):
    """Return {c2c outing id: [route reference]}: its associated routes.

    One query for the page; the title of each route in its best locale, as
    `_best_locales`.
    """
    if not document_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT DISTINCT ON (a.child_document_id, r.document_id)
                   a.child_document_id AS outing_id, r.document_id, l.title
            FROM guidebook.associations a
            JOIN guidebook.routes r ON r.document_id = a.parent_document_id
            JOIN guidebook.documents d
                ON d.document_id = r.document_id AND d.redirects_to IS NULL
            JOIN guidebook.documents_locales l ON l.document_id = r.document_id
            WHERE a.parent_document_type = 'r' AND a.child_document_type = 'o'
              AND a.child_document_id = ANY(CAST(:ids AS integer[]))
            ORDER BY a.child_document_id, r.document_id,
                     array_position(CAST(:priority AS text[]), l.lang::text)
                         NULLS LAST,
                     l.lang"""
        ),
        {'ids': _array(document_ids), 'priority': _lang_priority(pl)},
    )
    routes = {}
    for row in rows:
        routes.setdefault(row.outing_id, []).append(
            _ref(C2C, row.document_id, None, row.title)
        )
    return routes


# serialisation


def _credit(source):
    site, url = SITES.get(source, (source, ''))
    return {'site': site, 'site_url': url}


def _rating(row):
    rating = {
        'ski_rating_min': row['ski_rating_min'],
        'ski_rating_max': row['ski_rating_max'],
        'raw': row['rating_raw'],
        'system': row['rating_system'],
    }
    return rating if any(v is not None for v in rating.values()) else None


def _c2c_author(user):
    """Return the author of a c2c outing, as in the outings: `{user_id, name}`."""
    if not user:
        return None
    user_id, name = user
    return {'user_id': user_id, 'name': name}


def _partner_author(name):
    """Return the author of a partner outing: a name on the partner site.

    No c2c user, and its profile link on the site is not served.
    """
    return {'name': name} if name else None


def _relate(item, row, reference):
    """Add to an item how it relates to the reference: `relation`, and `match`.

    `match` is the c2c route the partner route of a partner outing is, when the
    relation is `route` (the best score if the outing names several).
    """
    relation = RELATIONS[row['rel']]
    item['relation'] = relation
    if relation == 'route' and row['source'] != C2C:
        scores = [
            reference.matches[row['source'], str(r['id'])]
            for r in row['partner_routes'] or []
            if isinstance(r, dict)
            and r.get('id')
            and (row['source'], str(r['id'])) in reference.matches
        ]
        if scores:
            item['match'] = {
                'document_id': reference.route_id,
                'title': reference.route_title,
                'score': max(scores),
            }


def _item(row, locales, authors, areas, titles, c2c_routes, waypoints):
    """Return an item of the answer, shaped as a c2c outing.

    The fields that are the same are named alike (`type`, `document_id`,
    `title`, `date_start`, `date_end`, `author`, `activities`, `geometry`), so
    that the clients show both alike. A partner outing has no `document_id` (it
    is no c2c document): `id` identifies it, `source` and `url` tell its site
    and page.
    """
    c2c = row['source'] == C2C
    document_id = row['document_id']
    if c2c:
        lang, title, conditions = locales.get(document_id, (None, '', None))
        author = _c2c_author(authors.get(document_id))
        area_ids = areas.get(document_id, [])
    else:
        lang, title = row['lang'], row['title']
        # the texts of the partner sites are never served (`texts`)
        conditions = None
        author = _partner_author(row['author'])
        area_ids = row['area_ids'] or []
    # a partner outing is one day; a c2c outing ends on `date`
    start = (row['date_start'] or row['date']).isoformat()
    end = row['date'].isoformat()
    geometry = None
    if row['geojson']:
        geometry = {'geom': row['geojson'], 'quality': row['geom_quality']}
    return {
        'type': 'o',
        'id': f'{row["source"]}:{row["external_id"]}',
        'source': row['source'],
        **({'document_id': document_id} if c2c else {}),
        'url': row['url'],
        'title': title,
        'lang': lang,
        # `date` (the last day) for the lists, `date_start` and `date_end` as
        # the outings
        'date': end,
        'date_start': start,
        'date_end': end,
        'author': author,
        'activities': row['activities'],
        'source_activity': row['source_activity'],
        'rating': _rating(row),
        'steep': row['steep'],
        'elevation_max': row['elevation_max'],
        'height_diff_up': row['height_diff_up'],
        'orientations': row['orientations'] or [],
        'snow': row['snow'],
        'gpx_url': row['gpx_url'],
        'has_track': bool(row['has_track']),
        # the route(s) of the outing, the same shape for both sides
        'routes': c2c_routes.get(row['row_id'], []) if c2c else _partner_routes(row),
        # the c2c waypoints a partner outing goes through (none for a c2c one:
        # its routes lead to them)
        'waypoints': [] if c2c else waypoints.get(row['row_id'], []),
        'region': row['region'],
        'geometry': geometry,
        'areas': [titles[i] for i in sorted(area_ids) if i in titles],
        'credit': _credit(row['source']),
        # c2c outings: the conditions (markdown, truncated) of the locale of the
        # title, as in the recent outings of the routes; None otherwise
        'conditions': conditions,
    }


def _iso(value):
    return value.isoformat() if value else None


def read_sources(session):
    """Return the health of the sources, as the listing and /sources give it."""
    rows = session.execute(
        text(
            """
            SELECT source, status, status_detail, last_success_at,
                   last_run_at, last_fetched, last_skipped
            FROM guidebook.partner_sources ORDER BY source"""
        )
    ).mappings()
    sources = {row['source']: row for row in rows}
    result = []
    # a source that never ran has no row yet: it is listed all the same
    for name in sorted({*sources, *SOURCE_NAMES}):
        row = sources.get(name)
        site, url = SITES.get(name, (name, ''))
        result.append(
            {
                'source': name,
                'site_name': site,
                'site_url': url,
                'status': row['status'] if row else 'never_run',
                'status_detail': row['status_detail'] if row else None,
                'last_success_at': _iso(row['last_success_at']) if row else None,
                'last_run_at': _iso(row['last_run_at']) if row else None,
                'last_fetched': row['last_fetched'] if row else None,
                'last_skipped': (row['last_skipped'] or {}) if row else {},
            }
        )
    return result


def _reference(session, params):
    """Return the `Reference` of `for_route`/`for_waypoint`, or None."""
    if params.get('for_route') is None and params.get('for_waypoint') is None:
        return None
    # not at the top of the module: views.partner_routes imports this one
    from c2corg_api.views.partner_routes import resolve_reference

    return resolve_reference(session, params)


def _list(session, params):
    reference = _reference(session, params)
    if reference is None and not params['w']:
        # the span was left to 366 days for a reference, which is not one: the
        # span of a listing without
        start, end = params['date']
        if (end - start).days > MAX_SPAN_DAYS:
            raise InvalidParam('date')
    total, rows = _query_page(session, params, reference)
    pl = params['pl']
    c2c_ids = [r['document_id'] for r in rows if r['source'] == C2C]
    locales = _best_locales(session, c2c_ids, pl)
    authors = _authors(session, c2c_ids)
    areas = _outing_areas(session, c2c_ids)
    area_ids = {i for ids in areas.values() for i in ids}
    area_ids.update(i for r in rows for i in r['area_ids'] or [])
    titles = _area_titles(session, area_ids, pl)
    routes = _c2c_routes(session, c2c_ids, pl)
    waypoints = _partner_waypoints(
        session, [r['row_id'] for r in rows if r['source'] != C2C]
    )
    items = [
        _item(row, locales, authors, areas, titles, routes, waypoints) for row in rows
    ]
    if reference is not None:
        for item, row in zip(items, rows, strict=True):
            _relate(item, row, reference)
    return {
        'total': total,
        'items': items,
        # the health of the sources, the status of the listing at a glance
        'sources': [
            {
                'source': s['source'],
                'status': s['status'],
                'last_success_at': s['last_success_at'],
            }
            for s in read_sources(session)
        ],
    }


def list_partner_outings(session, params):
    """Return {total, items, sources}, cached for `CACHE_EXPIRATION` seconds."""
    return get_or_create(
        cache_partner_outings,
        cache_key(params),
        lambda: _list(session, params),
        expiration_time=CACHE_EXPIRATION,
    )


def list_sources(session):
    """Return {sources}: the health rows, never the cursor nor a secret."""
    return {'sources': read_sources(session)}


# the track of a partner outing

TRACK_CACHE_SECONDS = 3600


def _attribution(source, author, licence):
    site = SITES.get(source, (source, ''))[0]
    owner = f'{author} / {site}' if author else site
    return f'© {owner} — {licence}' if licence else f'© {owner}'


def read_track(session, item_id):
    """Return the GeoJSON Feature (EPSG:4326) of the track of an outing, or None.

    `item_id` is the id of a listing item, `<source>:<external id>`; c2c
    outings and partner outings without a track have none.
    """
    source, sep, external_id = str(item_id).partition(':')
    if not sep or source == C2C or source not in REGISTRY or not external_id:
        return None
    row = (
        session.execute(
            text(
                """
                SELECT p.source, p.external_id, p.url, p.gpx_url, p.author,
                       t.point_count, t.simplified,
                       ST_AsGeoJSON(ST_Transform(t.geom, 4326), 6) AS geojson
                FROM guidebook.partner_tracks t
                JOIN guidebook.partner_outings p
                    ON p.source = t.source AND p.external_id = t.external_id
                WHERE t.source = :source AND t.external_id = :external_id
                  AND t.geom IS NOT NULL
                  -- only the file the outing still links to: a removed or
                  -- replaced link leaves an old track that is not served
                  AND p.gpx_url IS NOT NULL AND t.gpx_url = p.gpx_url"""
            ),
            {'source': source, 'external_id': external_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    licence = getattr(REGISTRY[source], 'TRACK_LICENCE', None)
    return {
        'type': 'Feature',
        'id': f'{source}:{external_id}',
        'geometry': json.loads(row['geojson']),
        'properties': {
            'source': source,
            'url': row['url'],
            'gpx_url': row['gpx_url'],
            'author': row['author'],
            'attribution': _attribution(source, row['author'], licence),
            'licence': licence,
            'point_count': row['point_count'],
            'simplified': row['simplified'],
        },
    }
