"""The routes of the partner sites, served as routes of c2c.

A partner route is a row of `guidebook.partner_routes` (jobs/partner_routes.py),
named by `(source, id)` as the partner outings name their routes; its waypoints
are `guidebook.partner_route_waypoints`. The row is shown as the item of a c2c
route listing: the facts are the c2c fields. What is derived, not stored: its
outings (those that name it: the count and the dates), and the c2c route it is
(`match`), found at every answer by comparing titles with the c2c routes of the
same summits (partners/route_matching.py). Plain PostgreSQL, every value a bound
parameter.
"""

from dataclasses import dataclass, field

from sqlalchemy import text

from c2corg_api.caching import cache_partner_outings, get_or_create
from c2corg_api.models.common import attributes
from c2corg_api.models.partner_outing import WAYPOINT_ROLES
from c2corg_api.partners import normalise, route_matching
from c2corg_api.partners.sources import REGISTRY, SOURCE_NAMES
from c2corg_api.views.partner_common import (
    DEFAULT_LIMIT,
    MAX_SPAN_DAYS_WAYPOINT,
    InvalidParam,
    area_titles,
    array_literal,
    cache_key,
    credit,
    parse_act,
    parse_bool,
    parse_date,
    parse_id,
    parse_lang,
    parse_limit,
    parse_offset,
    resolve_waypoints,
    split_tokens,
)

CACHE_EXPIRATION = 120

# the part of the answer cache key that tells it from the listing's
CACHE_KIND = 'partner-routes'

# what a partner route has that c2c has not, served as it is stored
EXTRA_FACTS = ('ski_rating_min', 'grades_raw', 'start')
# the facts the API serves (`summits` are used to link the route, not served)
SERVED_FACTS = (*normalise.ROUTE_FACT_FIELDS, *EXTRA_FACTS)

# how a waypoint link was found, the surest first (a merged waypoint keeps one)
METHOD_ORDER = ('manual', 'name_geom', 'geom', 'name', 'outing')


# parameters


def _sources(value):
    # the partner sites only: c2c has no partner routes
    sources = sorted(set(split_tokens('sources', value)))
    if not set(sources) <= set(SOURCE_NAMES):
        raise InvalidParam('sources')
    return sources


_PARSERS = {
    'w': parse_id('w'),
    'r': parse_id('r'),
    'act': parse_act,
    'sources': _sources,
    'date': parse_date,
    'all': parse_bool('all'),
    'pl': parse_lang,
    'limit': parse_limit,
    'offset': parse_offset,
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
VISIBLE_DOCUMENT = "d.redirects_to IS NULL AND d.quality <> 'empty'"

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
    WHERE {VISIBLE_DOCUMENT}"""  # nosec B608 (constant SQL)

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
    WHERE {VISIBLE_DOCUMENT}"""  # nosec B608 (constant SQL)

# the waypoints of a route: its main waypoint, and the ones associated to it
ROUTE_WAYPOINTS_SQL = """
    SELECT r.main_waypoint_id AS document_id FROM guidebook.routes r
    WHERE r.document_id = :r AND r.main_waypoint_id IS NOT NULL
    UNION
    SELECT a.parent_document_id FROM guidebook.associations a
    WHERE a.parent_document_type = 'w' AND a.child_document_type = 'r'
      AND a.child_document_id = :r"""

# The c2c routes of some waypoints (the main waypoint, or an association), one
# row per locale: the title alone and the prefix (the summit) the matcher reads,
# and the language, which gives the title of a match
C2C_ROUTES_SQL = f"""
    SELECT x.waypoint_id, r.document_id, r.activities::text[] AS activities,
           l.lang, l.title, rl.title_prefix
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
    WHERE {VISIBLE_DOCUMENT}"""  # nosec B608 (constant SQL)

# the routes that lead to waypoints: those with a link to one of `:w_ids`
LINKED_ROUTES = (
    'r.id IN (SELECT rw.route_id FROM guidebook.partner_route_waypoints rw'
    ' WHERE rw.document_id = ANY(CAST(:w_ids AS integer[])))'
)
# the routes named by `(source, id)` pairs: `:sources[n]` with `:ids[n]`
NAMED_ROUTES = (
    '(r.source, r.external_id) IN (SELECT k.source, k.external_id'
    ' FROM unnest(CAST(:sources AS text[]), CAST(:ids AS text[]))'
    ' AS k(source, external_id))'
)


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


def routes_query(params, w_ids=None, keys=None):
    """Return `(sql, binds)`: the partner routes of waypoints or of `keys`.

    The routes with a link to one of the waypoints `w_ids`, or those named by the
    `(source, id)` pairs `keys`, with the count and the dates of the outings that
    name them (in `date`, of the activities `act`, if given) and the filter
    `sources`. A route no such outing names is not listed. Its `facts` are those
    of its outings under those of the site. The outings are found by the
    index of `partner_outings.routes` (containment).
    """
    if keys is not None:
        selection = NAMED_ROUTES
        binds = {'sources': [s for s, _ in keys], 'ids': [i for _, i in keys]}
    else:
        selection = LINKED_ROUTES
        binds = {'w_ids': array_literal(w_ids)}
    # the outings that count: in the window, of the activities asked
    counted = ''
    if params.get('date'):
        binds['start'], binds['end'] = params['date']
        counted += ' AND p.date BETWEEN :start AND :end'
    if params.get('act'):
        binds['act'] = array_literal(params['act'])
        counted += ' AND p.activities && CAST(:act AS guidebook.activity_type[])'
    where = [selection, 'o.outing_count > 0']
    if params.get('sources'):
        binds['only'] = array_literal(params['sources'])
        where.append('r.source = ANY(CAST(:only AS text[]))')
    sql = f"""
        SELECT r.id, r.source, r.external_id, r.title, r.lang, r.url,
               r.activities::text[] AS activities,
               NULLIF(COALESCE(r.outing_facts, '{{}}'::jsonb)
                      || COALESCE(r.facts, '{{}}'::jsonb), '{{}}'::jsonb) AS facts,
               r.licence,
               r.geom_quality, r.area_ids, ST_AsGeoJSON(r.geom, 1, 0) AS geojson,
               o.outing_count, o.first_outing_date, o.last_outing_date
        FROM guidebook.partner_routes r
        CROSS JOIN LATERAL (
            SELECT count(*) AS outing_count,
                   min(p.date) AS first_outing_date,
                   max(p.date) AS last_outing_date
            FROM guidebook.partner_outings p
            WHERE p.source = r.source
              AND p.routes @> jsonb_build_array(
                  jsonb_build_object('id', r.external_id)){counted}) o
        WHERE {' AND '.join(where)}"""  # nosec B608 (constant SQL, values bound)
    return sql, binds


def load_routes(session, params, w_ids=None, keys=None):
    """Return the partner routes of waypoints or of `keys` (`routes_query`)."""
    if keys is not None and not keys:
        return []
    sql, binds = routes_query(params, w_ids, keys)
    return [dict(row) for row in session.execute(text(sql), binds).mappings()]


def load_links(session, route_ids):
    """Return `{route id: [link]}`: the c2c waypoints the routes lead to.

    A link is `{document_id, role, position, method, score}`. A waypoint merged
    into another since is served as that one, once per role, by the surest
    method then the lowest position. The summits first (the order of
    `WAYPOINT_ROLES`), then by position.
    """
    if not route_ids:
        return {}
    rows = session.execute(
        text(
            """
            SELECT rw.route_id, COALESCE(d.redirects_to, rw.document_id) AS document_id,
                   rw.role, rw.position, rw.method, rw.score
            FROM guidebook.partner_route_waypoints rw
            JOIN guidebook.documents d ON d.document_id = rw.document_id
            WHERE rw.route_id = ANY(CAST(:ids AS integer[]))"""
        ),
        {'ids': array_literal(sorted(route_ids))},
    )
    best = {}
    for row in rows.mappings():
        key = row['route_id'], row['document_id'], row['role']
        rank = (METHOD_ORDER.index(row['method']), row['position'])
        if key not in best or rank < best[key][0]:
            best[key] = rank, dict(row)
    links = {}
    for _rank, row in sorted(best.values(), key=lambda item: _link_order(item[1])):
        links.setdefault(row.pop('route_id'), []).append(row)
    return links


def _link_order(link):
    roles = {role: n for n, role in enumerate(WAYPOINT_ROLES)}
    return (
        link['route_id'],
        roles.get(link['role'], len(roles)),
        link['position'],
        link['document_id'],
    )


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
        {'ids': array_literal(sorted(document_ids))},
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


# the match with the c2c routes


def _summits(links):
    return {link['document_id'] for link in links if link['role'] == 'summit'}


def _match(route, links, titles, routes_of, queried):
    """Return `{document_id, score, method}`, or None: the c2c route a route is.

    The candidates are the c2c routes of the queried waypoints and of the
    route's summits, so the match does not depend on which waypoint was asked.
    """
    summits = _summits(links)
    candidates = [row for t in queried | summits for row in routes_of.get(t, ())]
    names = [title for s in sorted(summits) for _lang, title in titles.get(s, ())]
    picked = route_matching.pick_route(
        route['title'], set(route['activities']), candidates, names
    )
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
    rows = session.execute(text(C2C_ROUTES_SQL), {'ids': array_literal(ids)}).mappings()
    for row in rows:
        routes.setdefault(target_of[row['waypoint_id']], []).append(row)
    return routes


@dataclass
class Analysis:
    """The partner routes `rows`, with what the answers need to describe them."""

    rows: list
    # {route id: [link]}
    links: dict = field(default_factory=dict)
    # {document id: [(lang, title)]}: the waypoints of the links (and more)
    titles: dict = field(default_factory=dict)
    # {route id: {document_id, score, method} or None}
    matches: dict = field(default_factory=dict)
    # {document id: [(lang, title)]}: the c2c routes the matches are
    match_titles: dict = field(default_factory=dict)


def analyse(session, rows, resolved, extra_titles=()):
    """Return the `Analysis` of the partner routes `rows`.

    `resolved` is `resolve_waypoints`'s answer for the waypoints asked for, which
    compete with the summits of each route as the places its c2c route is looked for.
    `titles` also has the locales of the documents `extra_titles`.
    """
    if not rows:
        return Analysis(rows)
    links = load_links(session, [r['id'] for r in rows])
    linked = {link['document_id'] for ls in links.values() for link in ls}
    titles = _locale_titles(session, linked | set(extra_titles))
    queried = set(resolved)
    # the competing routes: those of the queried waypoints and of the summits
    summit_targets = {t for ls in links.values() for t in _summits(ls)}
    candidates = _candidate_routes(
        session,
        {**resolve_waypoints(session, summit_targets), **resolved},
        queried | summit_targets,
    )
    matches = {
        r['id']: _match(r, links.get(r['id'], ()), titles, candidates, queried)
        for r in rows
    }
    matched = {m['document_id'] for m in matches.values() if m}
    match_titles = {}
    for candidate in (c for cs in candidates.values() for c in cs):
        if candidate['document_id'] in matched:
            match_titles.setdefault(candidate['document_id'], []).append(
                (candidate['lang'], candidate['title'])
            )
    return Analysis(rows, links, titles, matches, match_titles)


# the items


def _url(route):
    build = getattr(REGISTRY.get(route['source']), 'route_url', lambda _id: None)
    return route['url'] or build(route['external_id'])


def _item(route, analysis, areas, pl):
    """Return the item of a route: the fields of a c2c route listing item.

    A partner route is no document (`document_id` is null): `id` identifies it.
    The facts are named as the c2c fields (flat), `waypoints` are its links.
    """
    facts = route['facts'] or {}
    match = analysis.matches.get(route['id'])
    if match:
        title = _best_title(analysis.match_titles.get(match['document_id']), pl)
        match = {**match, 'title': title}
    geometry = None
    if route['geojson']:
        geometry = {'geom': route['geojson'], 'quality': route['geom_quality']}
    return {
        'type': 'r',
        'document_id': None,
        'id': f'{route["source"]}:{route["external_id"]}',
        'source': route['source'],
        'url': _url(route),
        'title': route['title'],
        'lang': route['lang'],
        'activities': sorted(route['activities']),
        **{key: facts[key] for key in SERVED_FACTS if key in facts},
        'waypoints': [
            {
                'document_id': link['document_id'],
                'title': _best_title(analysis.titles.get(link['document_id']), pl),
                'role': link['role'],
                'method': link['method'],
                'score': link['score'],
            }
            for link in analysis.links.get(route['id'], ())
        ],
        'geometry': geometry,
        'areas': [areas[i] for i in sorted(route['area_ids'] or ()) if i in areas],
        'credit': credit(route['source']),
        'licence': route['licence'],
        'outing_count': route['outing_count'],
        'first_outing_date': route['first_outing_date'].isoformat(),
        'last_outing_date': route['last_outing_date'].isoformat(),
        'match': match,
    }


def items_of(session, analysis, pl):
    """Return the items of the routes of an `Analysis`, in its order."""
    area_ids = {i for r in analysis.rows for i in r['area_ids'] or ()}
    areas = area_titles(session, area_ids, pl)
    return [_item(r, analysis, areas, pl) for r in analysis.rows]


def route_items(session, keys, resolved, pl):
    """Return the items of the partner routes named by the pairs `keys`.

    `(source, id)` pairs, e.g. those of the outings of a page. Newest outing
    first; no window, no filter. `resolved`: see `analyse`.
    """
    rows = load_routes(session, {}, keys=sorted(keys))
    rows.sort(key=lambda r: (r['source'], r['external_id']))
    rows.sort(key=lambda r: (r['last_outing_date'], r['outing_count']), reverse=True)
    return items_of(session, analyse(session, rows, resolved), pl)


def _list(session, params):
    r = params['r']
    if r is not None:
        route_id, asked = _route_waypoints(session, r)
    else:
        route_id, asked = None, [params['w']]
    resolved = resolve_waypoints(session, asked)
    empty = {'total': 0, 'items': []}
    if not resolved:
        return empty
    w_ids = sorted({i for ids in resolved.values() for i in ids})
    analysis = analyse(session, load_routes(session, params, w_ids), resolved)
    rows = analysis.rows
    if r is not None and not params['all']:
        # the routes of the route: those whose best match it is
        rows = [
            row
            for row in rows
            if (m := analysis.matches[row['id']]) and m['document_id'] == route_id
        ]
    # newest last outing first, then the most outings; the id keeps it stable
    rows.sort(key=lambda row: (row['source'], row['external_id']))
    rows.sort(
        key=lambda row: (row['last_outing_date'], row['outing_count']), reverse=True
    )
    page = rows[params['offset'] : params['offset'] + params['limit']]
    analysis.rows = page
    return {'total': len(rows), 'items': items_of(session, analysis, params['pl'])}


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
    ids merged into them, `resolved` as `{waypoint: [ids]}`. A route has
    `route_id`, `route_ids` (with the merged ones) and `matches`, `{(source, route
    id): score}` of its partner routes.
    """

    kind: str  # 'route' or 'waypoint'
    waypoint_ids: list = field(default_factory=list)
    resolved: dict = field(default_factory=dict)
    route_id: int | None = None
    route_ids: list = field(default_factory=list)
    route_title: str | None = None
    matches: dict = field(default_factory=dict)


def routes_matching(session, route_id, resolved):
    """Return `({(source, route id): score}, titles)` of the partner routes of a route.

    As `GET /partner-routes?r=<route_id>` without a filter (`analyse`): every
    partner route that leads to the waypoints `resolved` counts, so what is a
    route of the route does not depend on the window. `titles` has its locales.
    """
    no_filter = {'date': None, 'act': None, 'sources': None}
    w_ids = sorted({i for ids in resolved.values() for i in ids})
    analysis = analyse(
        session,
        load_routes(session, no_filter, w_ids),
        resolved,
        extra_titles=[route_id],
    )
    found = [
        row
        for row in analysis.rows
        if (m := analysis.matches[row['id']]) and m['document_id'] == route_id
    ]
    # the routes with the most outings, when there are more than the listing reads
    found.sort(key=lambda r: (-r['outing_count'], r['source'], r['external_id']))
    matches = {
        (row['source'], row['external_id']): analysis.matches[row['id']]['score']
        for row in found[:MAX_MATCHED_ROUTES]
    }
    return matches, analysis.titles


def resolve_reference(session, params):
    """Return the `Reference` of `for_route` or `for_waypoint`, or None.

    None when none is asked or the document is unknown (empty, another type):
    the listing then answers as without. A merged document answers as its target.
    """
    if params.get('for_route') is not None:
        route_id, asked = _route_waypoints(session, params['for_route'])
        if route_id is None:
            return None
        resolved = resolve_waypoints(session, [*asked, route_id])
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
        resolved = resolve_waypoints(session, [target])
        reference = Reference('waypoint')
    else:
        return None
    reference.resolved = resolved
    reference.waypoint_ids = sorted({i for ids in resolved.values() for i in ids})
    return reference
