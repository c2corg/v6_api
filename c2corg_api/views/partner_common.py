"""What the views of the partner outings and routes share.

The parameters of the listings (parsed from the strings of the query,
`InvalidParam` when one is wrong), their cache key, the credit of the sites, and
the helpers that read documents of c2c (the waypoints asked for as the ones they
were merged into, the titles of areas).
"""

import datetime
import json

from sqlalchemy import text

from c2corg_api import caching
from c2corg_api.models.common import attributes
from c2corg_api.partners.sources import REGISTRY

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


def split_tokens(name, value):
    tokens = [token.strip() for token in value.split(',')]
    if not all(tokens):
        raise InvalidParam(name)
    return tokens


def parse_day(value):
    try:
        return datetime.date.fromisoformat(value.strip())
    except ValueError:
        raise InvalidParam('date') from None


def parse_date(value):
    parts = value.split(',')
    if len(parts) > 2:
        raise InvalidParam('date')
    start = parse_day(parts[0])
    end = parse_day(parts[1]) if len(parts) == 2 else start
    if end < start:
        raise InvalidParam('date')
    return start, end


def parse_act(value):
    activities = sorted(set(split_tokens('act', value)))
    if not set(activities) <= set(attributes.activities):
        raise InvalidParam('act')
    return activities


def parse_bool(name):
    def parse(value):
        value = value.strip().lower()
        if value in _TRUE:
            return True
        if value in _FALSE:
            return False
        raise InvalidParam(name)

    return parse


def parse_lang(value):
    if value not in attributes.default_langs:
        raise InvalidParam('pl')
    return value


def parse_limit(value):
    try:
        limit = int(value)
    except ValueError:
        raise InvalidParam('limit') from None
    if not 1 <= limit <= MAX_LIMIT:
        raise InvalidParam('limit')
    return limit


def parse_offset(value):
    try:
        offset = int(value)
    except ValueError:
        raise InvalidParam('offset') from None
    if offset < 0:
        raise InvalidParam('offset')
    return offset


def parse_id(name):
    def parse(value):
        try:
            document_id = int(value)
        except ValueError:
            raise InvalidParam(name) from None
        if document_id < 1:
            raise InvalidParam(name)
        return document_id

    return parse


def cache_key(params, kind='outings'):
    """Return the cache key of a listing: the cache version, the parameters."""
    return '{}-{}-{}'.format(
        caching.CACHE_VERSION,
        kind,
        json.dumps(params, sort_keys=True, default=str, separators=(',', ':')),
    )


def array_literal(values):
    # an array literal, for a bound parameter cast by the query
    return '{' + ','.join(str(v) for v in values) + '}'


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


def resolve_waypoints(session, document_ids):
    """Return {waypoint: [ids]}: each one as what it was merged into, and the ids.

    The ids are the waypoint itself and every id merged into it, sorted. A
    document that does not exist is not in the answer. Resolved once, so that
    the filters on the ids are plain `= ANY` on indexed columns.
    """
    if not document_ids:
        return {}
    rows = session.execute(
        text(RESOLVE_SQL), {'ids': array_literal(sorted(document_ids))}
    ).all()
    resolved = {}
    for target, document_id in rows:
        resolved.setdefault(target, set()).add(document_id)
    return {target: sorted(ids) for target, ids in resolved.items()}


def lang_priority(pl):
    langs = [pl] if pl else []
    return array_literal(langs + attributes.langs_priority)


def area_titles(session, area_ids, pl):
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
        {'ids': array_literal(sorted(area_ids)), 'priority': lang_priority(pl)},
    )
    return {
        row.document_id: {
            'document_id': row.document_id,
            'area_type': row.area_type,
            'title': row.title,
        }
        for row in rows
    }


def credit(source):
    site, url = SITES.get(source, (source, ''))
    return {'site': site, 'site_url': url}
