"""The routes of the partner sites, derived from their outings."""
# No table behind it: a partner route is a (source, route id) found in the `routes`
# of the partner outings linked to the c2c waypoints asked for
# (`guidebook.partner_outing_waypoints`), matched at every answer to the c2c routes
# of the same summits (partners/route_matching.py). Plain PostgreSQL 9.6, every
# value a bound parameter.

import datetime
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import text

from c2corg_api.caching import cache_partner_outings, get_or_create
from c2corg_api.models.common import attributes
from c2corg_api.models.partner_outing import WAYPOINT_ROLES
from c2corg_api.partners import route_matching
from c2corg_api.partners.sources import REGISTRY, SOURCE_NAMES
from c2corg_api.views.partner_outings import (
    DEFAULT_LIMIT,
    MAX_SPAN_DAYS_WAYPOINT,
    InvalidParam,
    _act,
    _array,
    _bool,
    _credit,
    _date,
    _id,
    _lang,
    _limit,
    _offset,
    _resolve,
    _tokens,
    cache_key,
)

CACHE_EXPIRATION = 120

# the part of the answer cache key that tells it from the listing's
CACHE_KIND = 'partner-routes'


# parameters


def _sources(value):
    # the partner sites only: c2c has no partner routes
    sources = sorted(set(_tokens('sources', value)))
    if not set(sources) <= set(SOURCE_NAMES):
        raise InvalidParam('sources')
    return sources


_PARSERS = {
    'w': _id('w'),
    'r': _id('r'),
    'act': _act,
    'sources': _sources,
    'date': _date,
    'all': _bool('all'),
    'pl': _lang,
    'limit': _limit,
    'offset': _offset,
}


def parse_params(raw):
    """Return the normalised parameters, or raise `InvalidParam`.

    Every key is there, None when not given (`all` is a boolean). `w` or `r` is
    required, not both; no default `date` window.
    """
    params = {}
    for name, parse in _PARSERS.items():
        value = raw.get(name)
        params[name] = parse(value) if value not in (None, '') else None
    if params['w'] is None and params['r'] is None:
        raise InvalidParam('w', 'w or r is required')
    if params['w'] is not None and params['r'] is not None:
        raise InvalidParam('r', 'w and r cannot be used together')
    if params['date'] is not None:
        start, end = params['date']
        if (end - start).days > MAX_SPAN_DAYS_WAYPOINT:
            raise InvalidParam('date')
    params['all'] = bool(params['all'])
    if params['limit'] is None:
        params['limit'] = DEFAULT_LIMIT
    if params['offset'] is None:
        params['offset'] = 0
    return params


# SQL

# a route of c2c, as the c2c branch of the outings sees the documents: not
# redirected (merged), not empty
VISIBLE_ROUTE = "d.redirects_to IS NULL AND d.quality <> 'empty'"

# the route `r`, as the route it was merged into, when it is shown
ROUTE_SQL = f"""
    WITH target AS (
        SELECT COALESCE(
            (SELECT m.redirects_to FROM guidebook.documents m
             WHERE m.document_id = :r), :r) AS document_id)
    SELECT t.document_id
    FROM target t
    JOIN guidebook.routes r ON r.document_id = t.document_id
    JOIN guidebook.documents d ON d.document_id = t.document_id
    WHERE {VISIBLE_ROUTE}"""  # nosec B608 (constant SQL)

# the waypoint `w`, as the one it was merged into, when shown (`for_waypoint`)
WAYPOINT_SQL = f"""
    WITH target AS (
        SELECT COALESCE(
            (SELECT m.redirects_to FROM guidebook.documents m
             WHERE m.document_id = :w), :w) AS document_id)
    SELECT t.document_id
    FROM target t
    JOIN guidebook.waypoints w ON w.document_id = t.document_id
    JOIN guidebook.documents d ON d.document_id = t.document_id
    WHERE {VISIBLE_ROUTE}"""  # nosec B608 (constant SQL)

# the waypoints of a route: its main waypoint, and the ones associated to it
ROUTE_WAYPOINTS_SQL = """
    SELECT r.main_waypoint_id AS document_id FROM guidebook.routes r
    WHERE r.document_id = :r AND r.main_waypoint_id IS NOT NULL
    UNION
    SELECT a.parent_document_id FROM guidebook.associations a
    WHERE a.parent_document_type = 'w' AND a.child_document_type = 'r'
      AND a.child_document_id = :r"""

# The c2c routes of some waypoints (the main waypoint, or an association), one
# row per locale: the title alone and the prefix (the summit) the matcher reads
C2C_ROUTES_SQL = f"""
    SELECT x.waypoint_id, r.document_id, r.activities::text[] AS activities,
           l.title, rl.title_prefix
    FROM (
        SELECT r.main_waypoint_id AS waypoint_id, r.document_id
        FROM guidebook.routes r
        WHERE r.main_waypoint_id = ANY(CAST(:ids AS integer[]))
        UNION
        SELECT a.parent_document_id, a.child_document_id
        FROM guidebook.associations a
        WHERE a.parent_document_type = 'w' AND a.child_document_type = 'r'
          AND a.parent_document_id = ANY(CAST(:ids AS integer[]))) x
    JOIN guidebook.routes r ON r.document_id = x.document_id
    JOIN guidebook.documents d ON d.document_id = r.document_id
    JOIN guidebook.documents_locales l ON l.document_id = r.document_id
    LEFT JOIN guidebook.routes_locales rl ON rl.id = l.id
    WHERE {VISIBLE_ROUTE}"""  # nosec B608 (constant SQL)


def _route_waypoints(session, r):
    """Return `(route id, [waypoint ids])` of a route shown, or `(None, [])`.

    The route as the one it was merged into; its waypoints are its main waypoint
    and the ones associated to it.
    """
    route_id = session.execute(text(ROUTE_SQL), {'r': r}).scalar()
    if route_id is None:
        return None, []
    ids = session.execute(text(ROUTE_WAYPOINTS_SQL), {'r': route_id}).scalars()
    return route_id, sorted(ids)


def outing_routes_query(params, w_ids):
    """Return `(sql, binds)`: one row per outing and route entry, newest outing first.

    An outing without `routes` (NULL or `[]`) gives none. The outings are found by
    the index of the links by waypoint, then their rows by primary key.
    """
    where = [
        'p.id IN (SELECT pw.outing_id FROM guidebook.partner_outing_waypoints pw'
        ' WHERE pw.document_id = ANY(CAST(:w_ids AS integer[])))',
        "jsonb_typeof(e.elem) = 'object'",
        "COALESCE(e.elem->>'id', '') <> ''",
    ]
    binds = {'w_ids': _array(w_ids)}
    if params['date']:
        binds['start'], binds['end'] = params['date']
        where.append('p.date BETWEEN :start AND :end')
    if params['act']:
        binds['act'] = _array(params['act'])
        where.append('p.activities && CAST(:act AS guidebook.activity_type[])')
    if params['sources']:
        binds['sources'] = _array(params['sources'])
        where.append('p.source = ANY(CAST(:sources AS text[]))')
    sql = f"""
        SELECT p.id AS outing_id, p.source, p.date,
               p.activities::text[] AS activities,
               p.ski_rating_min::text AS ski_rating_min,
               p.ski_rating_max::text AS ski_rating_max,
               p.elevation_max::integer AS elevation_max,
               p.height_diff_up::integer AS height_diff_up,
               p.orientations::text[] AS orientations,
               p.geom IS NOT NULL AS has_geom, p.geom_quality,
               e.elem->>'id' AS route_id,
               e.elem->>'title' AS route_title,
               e.elem->>'url' AS route_url,
               e.elem->'facts' AS route_facts
        FROM guidebook.partner_outings p
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE WHEN jsonb_typeof(p.routes) = 'array'
                 THEN p.routes ELSE '[]'::jsonb END) WITH ORDINALITY AS e(elem, n)
        WHERE {' AND '.join(where)}
        ORDER BY p.date DESC, p.id DESC, e.n"""  # nosec B608 (constant SQL, values bound)
    return sql, binds


def _outing_routes(session, params, w_ids):
    sql, binds = outing_routes_query(params, w_ids)
    return session.execute(text(sql), binds).mappings().all()


def _links(session, outing_ids):
    """Return {outing id: {(waypoint id, role)}}: the c2c waypoints the outings pass by.

    Any role; a waypoint merged into another since is served as that one.
    """
    if not outing_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT DISTINCT pw.outing_id,
                   COALESCE(d.redirects_to, pw.document_id) AS document_id,
                   pw.role
            FROM guidebook.partner_outing_waypoints pw
            JOIN guidebook.documents d ON d.document_id = pw.document_id
            WHERE pw.outing_id = ANY(CAST(:ids AS integer[]))"""
        ),
        {'ids': _array(sorted(outing_ids))},
    )
    links = {}
    for row in rows:
        links.setdefault(row.outing_id, set()).add((row.document_id, row.role))
    return links


def _locale_titles(session, document_ids):
    """Return {document id: [(lang, title)]}: every locale of the documents."""
    if not document_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT l.document_id, l.lang, l.title
            FROM guidebook.documents_locales l
            WHERE l.document_id = ANY(CAST(:ids AS integer[]))
            ORDER BY l.document_id, l.lang"""
        ),
        {'ids': _array(sorted(document_ids))},
    )
    titles = {}
    for row in rows:
        titles.setdefault(row.document_id, []).append((row.lang, row.title))
    return titles


def _best_title(locales, pl):
    """Return the title in `pl` first, then the usual order of the langs."""
    by_lang = dict(locales or ())
    for lang in ([pl] if pl else []) + attributes.langs_priority:
        if by_lang.get(lang):
            return by_lang[lang]
    return next(iter(by_lang.values()), None)


def _points(session, outing_ids):
    """Return {outing id: GeoJSON string} of the points of the outings."""
    if not outing_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT p.id, ST_AsGeoJSON(p.geom, 1, 0) AS geojson
            FROM guidebook.partner_outings p
            WHERE p.id = ANY(CAST(:ids AS integer[])) AND p.geom IS NOT NULL"""
        ),
        {'ids': _array(sorted(outing_ids))},
    )
    return {row.id: row.geojson for row in rows}


# the groups


@dataclass
class Group:
    """The outings of one partner route (source, route id) among those read."""

    source: str
    route_id: str
    outing_ids: list = field(default_factory=list)
    first: datetime.date | None = None
    last: datetime.date | None = None
    activities: set = field(default_factory=set)
    title: str | None = None
    stored_url: str | None = None
    elevation_max: int | None = None
    height_diff_up: int | None = None
    orientations: list = field(default_factory=list)
    ski_rating_min: str | None = None
    ski_rating_max: str | None = None
    # what the partner says of the route itself (`routes[].facts`), those of the
    # most recent outing that has them
    facts: dict | None = None
    point: tuple | None = None  # (outing id, quality) of the newest with a point

    def add(self, row, single=True):
        """Add an outing: they come newest first, so the first one's data lead."""
        self.outing_ids.append(row['outing_id'])
        day = row['date']
        self.first = day if self.first is None or day < self.first else self.first
        self.last = day if self.last is None or day > self.last else self.last
        self.activities.update(row['activities'] or ())
        self.title = self.title or row['route_title'] or None
        self.stored_url = self.stored_url or row['route_url'] or None
        if self.facts is None and isinstance(row['route_facts'], dict):
            self.facts = row['route_facts']
        # the columns of an outing say nothing of one route when it followed
        # several (the height difference of the day, not of each topo)
        if single:
            self._add_outing_data(row)
        if self.point is None and row['has_geom']:
            self.point = (row['outing_id'], row['geom_quality'])

    def _add_outing_data(self, row):
        if row['elevation_max'] is not None:
            self.elevation_max = max(row['elevation_max'], self.elevation_max or 0)
        if self.height_diff_up is None:
            self.height_diff_up = row['height_diff_up']
        if not self.orientations and row['orientations']:
            self.orientations = list(row['orientations'])
        ratings = attributes.ski_ratings
        low, high = row['ski_rating_min'], row['ski_rating_max']
        if low in ratings and (
            self.ski_rating_min is None
            or ratings.index(low) < ratings.index(self.ski_rating_min)
        ):
            self.ski_rating_min = low
        if high in ratings and (
            self.ski_rating_max is None
            or ratings.index(high) > ratings.index(self.ski_rating_max)
        ):
            self.ski_rating_max = high


def _groups(rows):
    """Return the groups of the rows by (source, route id), in the order met."""
    # an outing that lists a route twice counts once (its first entry)
    unique = {}
    for row in rows:
        unique.setdefault((row['outing_id'], row['source'], row['route_id']), row)
    unique = list(unique.values())
    routes_of = Counter(row['outing_id'] for row in unique)
    groups = {}
    for row in unique:
        key = (row['source'], row['route_id'])
        if key not in groups:
            groups[key] = Group(*key)
        groups[key].add(row, single=routes_of[row['outing_id']] == 1)
    return list(groups.values())


def _url(group):
    build = getattr(REGISTRY.get(group.source), 'route_url', lambda _id: None)
    return group.stored_url or build(group.route_id)


def _waypoints(group, links, titles, pl):
    """Return the waypoints of a group: [{document_id, title, role, outing_count}].

    The summits first (the order of `WAYPOINT_ROLES`), then the most visited.
    """
    counts = Counter(link for i in group.outing_ids for link in links.get(i, ()))
    order = {role: n for n, role in enumerate(WAYPOINT_ROLES)}
    return [
        {
            'document_id': document_id,
            'title': _best_title(titles.get(document_id), pl),
            'role': role,
            'outing_count': count,
        }
        for (document_id, role), count in sorted(
            counts.items(),
            key=lambda item: (order.get(item[0][1], len(order)), -item[1], item[0][0]),
        )
    ]


def _summits(group, links):
    """Return the ids of the summit waypoints of a group (merged ones followed)."""
    return {
        document_id
        for i in group.outing_ids
        for document_id, role in links.get(i, ())
        if role == 'summit'
    }


def _match(group, links, titles, routes_of, queried):
    """Return `{document_id, score, method}`, or None: the c2c route a group is.

    The candidates are the c2c routes of the queried waypoints and of the group's
    summits, so the match does not depend on which waypoint was asked.
    """
    summits = _summits(group, links)
    candidates = [row for t in queried | summits for row in routes_of.get(t, ())]
    names = [title for s in sorted(summits) for _lang, title in titles.get(s, ())]
    picked = route_matching.pick_route(group.title, group.activities, candidates, names)
    if picked is None:
        return None
    document_id, score = picked
    return {
        'document_id': document_id,
        'score': round(score, 3),
        'method': route_matching.METHOD,
    }


def _candidate_routes(session, resolved, targets):
    """Return {waypoint: [c2c route locale rows]} for the waypoints `targets`."""
    ids = sorted({i for t in targets for i in resolved.get(t, (t,))})
    target_of = {i: t for t in targets for i in resolved.get(t, (t,))}
    routes = {}
    if not ids:
        return routes
    rows = session.execute(text(C2C_ROUTES_SQL), {'ids': _array(ids)}).mappings()
    for row in rows:
        routes.setdefault(target_of[row['waypoint_id']], []).append(row)
    return routes


def analyse(session, params, resolved, extra_titles=()):
    """Return `([(group, match)], links, titles)` of the waypoints `resolved`.

    The partner routes of the outings linked to the waypoints (`resolved` is
    `_resolve`'s answer), each with the c2c route it is, or None. `links` are the
    waypoints of the outings and `titles` their locales (and those of the
    documents `extra_titles`). Nothing when no outing names a route.
    """
    w_ids = sorted({i for ids in resolved.values() for i in ids})
    groups = _groups(_outing_routes(session, params, w_ids))
    if not groups:
        return [], {}, {}
    links = _links(session, {i for g in groups for i in g.outing_ids})
    queried = set(resolved)
    linked = {document_id for pairs in links.values() for document_id, _role in pairs}
    titles = _locale_titles(session, linked | set(extra_titles))

    # the competing routes: those of the queried waypoints and of the summits
    summit_targets = {t for g in groups for t in _summits(g, links)}
    candidates = _candidate_routes(
        session,
        {**_resolve(session, summit_targets), **resolved},
        queried | summit_targets,
    )
    return (
        [
            (group, _match(group, links, titles, candidates, queried))
            for group in groups
        ],
        links,
        titles,
    )


def _route_fields(group):
    """Return the fields of a route: what its site says of it, else its outings'."""
    facts = group.facts or {}

    def pick(key, fallback):
        value = facts.get(key)
        return fallback if value in (None, [], {}) else value

    return {
        'orientations': pick('orientations', group.orientations),
        'height_diff_up': pick('height_diff_up', group.height_diff_up),
        'elevation_max': pick('elevation_max', group.elevation_max),
        'ski_rating_min': pick('ski_rating_min', group.ski_rating_min),
        'ski_rating_max': pick('ski_rating_max', group.ski_rating_max),
        'elevation_min': facts.get('elevation_min'),
        'height_diff_access': facts.get('height_diff_access'),
        'mtb_height_diff_portages': facts.get('mtb_height_diff_portages'),
        'route_length': facts.get('route_length'),
        'ratings': facts.get('ratings') or {},
        'grades_raw': facts.get('grades_raw') or {},
        'start': facts.get('start'),
    }


def _list(session, params):
    r = params['r']
    if r is not None:
        route_id, asked = _route_waypoints(session, r)
    else:
        route_id, asked = None, [params['w']]
    resolved = _resolve(session, asked)
    empty = {'total': 0, 'items': []}
    if not resolved:
        return empty
    analysed, links, titles = analyse(session, params, resolved)
    if not analysed:
        return empty
    items = []
    for group, match in analysed:
        if r is not None and not params['all']:
            # the routes of the route: those whose best match it is
            if match is None or match['document_id'] != route_id:
                continue
        items.append((group, match))

    # newest last outing first, then the most outings; the id keeps it stable
    items.sort(key=lambda item: (item[0].source, item[0].route_id))
    items.sort(key=lambda item: (item[0].last, len(item[0].outing_ids)), reverse=True)
    total = len(items)
    page = items[params['offset'] : params['offset'] + params['limit']]

    points = _points(
        session, [g.point[0] for g, _match_ in page if g.point is not None]
    )
    matched = {m['document_id'] for _g, m in page if m}
    route_titles = _locale_titles(session, matched)
    pl = params['pl']
    answer = []
    for group, match in page:
        if match:
            match = {
                **match,
                'title': _best_title(route_titles.get(match['document_id']), pl),
            }
        geometry = None
        if group.point is not None and points.get(group.point[0]):
            geometry = {'geom': points[group.point[0]], 'quality': group.point[1]}
        answer.append(
            {
                'id': f'{group.source}:{group.route_id}',
                'source': group.source,
                'url': _url(group),
                'title': group.title,
                'outing_count': len(group.outing_ids),
                'first_outing_date': group.first.isoformat(),
                'last_outing_date': group.last.isoformat(),
                'activities': sorted(group.activities),
                **_route_fields(group),
                'waypoints': _waypoints(group, links, titles, pl),
                'geometry': geometry,
                'credit': _credit(group.source),
                'match': match,
            }
        )
    return {'total': total, 'items': answer}


def list_partner_routes(session, params):
    """Return {total, items}, cached for `CACHE_EXPIRATION` seconds."""
    return get_or_create(
        cache_partner_outings,
        cache_key(params, CACHE_KIND),
        lambda: _list(session, params),
        expiration_time=CACHE_EXPIRATION,
    )


# the reference of the outings: `for_route` or `for_waypoint` of GET /partner-outings


# the most partner routes of a route that the listing of the outings looks for
# (the most outings first): the matches are few, this bounds the SQL
MAX_MATCHED_ROUTES = 50


@dataclass
class Reference:
    """The c2c route or waypoint `for_route`/`for_waypoint` of the outings is.

    `waypoint_ids`: its waypoints (a route's main and associated ones) and the
    ids merged into them. A route has `route_id`, `route_ids` (with the merged
    ones) and `matches`, `{(source, route id): score}` of its partner routes.
    """

    kind: str  # 'route' or 'waypoint'
    waypoint_ids: list = field(default_factory=list)
    route_id: int | None = None
    route_ids: list = field(default_factory=list)
    route_title: str | None = None
    matches: dict = field(default_factory=dict)


def routes_matching(session, route_id, resolved):
    """Return `({(source, route id): score}, titles)` of the partner routes of a route.

    As `GET /partner-routes?r=<route_id>` without a filter (`analyse`): every
    stored outing linked to the waypoints `resolved` counts, so what is a route
    of the route does not depend on the window. `titles` has its locales.
    """
    no_filter = {'date': None, 'act': None, 'sources': None}
    analysed, _links_, titles = analyse(
        session, no_filter, resolved, extra_titles=[route_id]
    )
    found = [
        (group, match)
        for group, match in analysed
        if match is not None and match['document_id'] == route_id
    ]
    # the routes with the most outings, when there are more than the listing reads
    found.sort(
        key=lambda item: (-len(item[0].outing_ids), item[0].source, item[0].route_id)
    )
    matches = {
        (group.source, group.route_id): match['score']
        for group, match in found[:MAX_MATCHED_ROUTES]
    }
    return matches, titles


def resolve_reference(session, params):
    """Return the `Reference` of `for_route` or `for_waypoint`, or None.

    None when none is asked or the document is unknown (empty, another type):
    the listing then answers as without. A merged document answers as its target.
    """
    if params.get('for_route') is not None:
        route_id, asked = _route_waypoints(session, params['for_route'])
        if route_id is None:
            return None
        resolved = _resolve(session, [*asked, route_id])
        route_ids = resolved.pop(route_id, [route_id])
        reference = Reference('route', route_id=route_id, route_ids=route_ids)
        if resolved:
            matches, titles = routes_matching(session, route_id, resolved)
            reference.matches = matches
            reference.route_title = _best_title(titles.get(route_id), params['pl'])
    elif params.get('for_waypoint') is not None:
        target = session.execute(
            text(WAYPOINT_SQL), {'w': params['for_waypoint']}
        ).scalar()
        if target is None:
            return None
        resolved = _resolve(session, [target])
        reference = Reference('waypoint')
    else:
        return None
    reference.waypoint_ids = sorted({i for ids in resolved.values() for i in ids})
    return reference
