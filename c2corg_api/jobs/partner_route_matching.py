"""Match the partner routes to the c2c documents (`partner_route_documents`).

Cheap and explainable rules, run after the routes of a harvest are upserted
(`match_routes(session, ids)`), and once for all of them to backfill
(`python -m c2corg_api.jobs.partner_route_matching <config_uri>`):

- `summit`: the c2c summit waypoint of the same folded name, with the altitude
  within the tolerance when the route has one (`partner_locations.matches`),
  within `SUMMIT_DISTANCE` of the summit point of the route when it has one
  (method `name_geom`, score = distance in metres), else the name alone, when
  exactly one waypoint has it (`name`).
- `access`: the c2c waypoints of type `access` (parking) within `ACCESS_DISTANCE`
  of the start point of the route, the two nearest (`geom`, score = distance).
- `route`: among the c2c routes of the matched summit (main waypoint or
  association) sharing an activity, the one whose title (with its prefix, the
  summit) is the most like the title of the partner route (Jaccard of the folded
  words, at least `MIN_SIMILARITY`); none when two are within `AMBIGUITY` of one
  another (`name`, score = similarity).

The non-manual matches of the routes are replaced by the new ones; a `manual`
match is never replaced nor deleted.
"""

import logging
import math
import sys
from collections import Counter, defaultdict

from sqlalchemy import delete, engine_from_config, text
from sqlalchemy.dialects.postgresql import insert

from c2corg_api.jobs.partner_locations import _candidates, _Hint, matches
from c2corg_api.models import DBSession, schema
from c2corg_api.models.partner_outing import PartnerRouteDocument
from c2corg_api.partners import places

log = logging.getLogger(__name__)

SUMMIT_DISTANCE = 500  # metres
ACCESS_DISTANCE = 300  # metres
MAX_ACCESS = 2
MIN_SIMILARITY = 0.5
AMBIGUITY = 0.1

ROUTES_SQL = f"""
    SELECT id, title, summit_name, elevation_max, activities::text[] AS activities,
           ST_X(ST_Transform(geom, 4326)) AS lon,
           ST_Y(ST_Transform(geom, 4326)) AS lat,
           ST_X(ST_Transform(start_geom, 4326)) AS start_lon,
           ST_Y(ST_Transform(start_geom, 4326)) AS start_lat
    FROM {schema}.partner_routes"""  # nosec B608 (constant SQL)

# the c2c waypoints of type access near the start of a route, with their distance
# in metres: the box (EPSG:3857 units, a metre is up to 2 of them below 60 N)
# uses the GiST index, the geography gives the distance
ACCESS_SQL = f"""
    SELECT w.document_id, d.dist
    FROM {schema}.waypoints w
    JOIN {schema}.documents doc
      ON doc.document_id = w.document_id AND doc.redirects_to IS NULL
    JOIN {schema}.documents_geometries g ON g.document_id = w.document_id
    CROSS JOIN LATERAL (SELECT ST_Distance(
        ST_Transform(g.geom, 4326)::geography,
        ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography) AS dist) d
    WHERE w.waypoint_type = 'access'
      AND g.geom && ST_Expand(
          ST_Transform(ST_SetSRID(ST_MakePoint(:lon, :lat), 4326), 3857), :box)
      AND d.dist <= :distance
    ORDER BY d.dist, w.document_id
    LIMIT :limit"""  # nosec B608 (constant SQL, values bound)

# the c2c routes of some waypoints: the main waypoint or an association
C2C_ROUTES_SQL = f"""
    SELECT x.waypoint_id, r.document_id, r.activities::text[] AS activities,
           l.title, rl.title_prefix
    FROM (
        SELECT main_waypoint_id AS waypoint_id, document_id
        FROM {schema}.routes WHERE main_waypoint_id = ANY(:ids)
        UNION
        SELECT parent_document_id, child_document_id FROM {schema}.associations
        WHERE parent_document_type = 'w' AND child_document_type = 'r'
          AND parent_document_id = ANY(:ids)) x
    JOIN {schema}.routes r ON r.document_id = x.document_id
    JOIN {schema}.documents d
      ON d.document_id = r.document_id AND d.redirects_to IS NULL
    JOIN {schema}.documents_locales l ON l.document_id = r.document_id
    LEFT JOIN {schema}.routes_locales rl ON rl.id = l.id"""  # nosec B608 (constant SQL)


def _distance(lon1, lat1, lon2, lat2):
    """Return the distance in metres between two WGS 84 points (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371000 * math.asin(math.sqrt(a))


def similarity(a, b):
    """Return the Jaccard index of the folded words of two titles."""
    words_a, words_b = set(places.full_key(a).split()), set(places.full_key(b).split())
    if not words_a or not words_b:
        return 0.0
    return len(words_a & words_b) / len(words_a | words_b)


def pick_route(title, activities, candidates):
    """Return `(document_id, similarity)` of the c2c route a title is, or None.

    `candidates` are rows of `C2C_ROUTES_SQL` (a route has a row per locale).
    The best one, when it is like enough and no other route is close to it.
    """
    best = defaultdict(float)
    for row in candidates:
        if not set(activities) & set(row['activities'] or ()):
            continue
        full = f'{row["title_prefix"] or ""} {row["title"]}'
        score = max(similarity(title, full), similarity(title, row['title']))
        best[row['document_id']] = max(best[row['document_id']], score)
    ranked = sorted(best.items(), key=lambda item: -item[1])
    if not ranked or ranked[0][1] < MIN_SIMILARITY:
        return None
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < AMBIGUITY:
        return None
    return ranked[0]


def _summit(route, found):
    """Return `(document_id, method, score)` of the summit of a route, or None."""
    if route['lon'] is not None:
        near = [
            (_distance(route['lon'], route['lat'], r['lon'], r['lat']), r)
            for r in found
        ]
        near = [(d, r) for d, r in near if d <= SUMMIT_DISTANCE]
        if len(near) == 1:
            return near[0][1]['waypoint_id'], 'name_geom', round(near[0][0], 1)
        return None
    if len(found) == 1:
        return found[0]['waypoint_id'], 'name', None
    return None


def match_routes(session, route_ids=None):
    """Match the routes (all when `route_ids` is None); return a Counter by role.

    Replaces their non-manual matches. Does not commit.
    """
    sql = ROUTES_SQL
    if route_ids is not None:
        if not route_ids:
            return Counter()
        sql += ' WHERE id = ANY(:ids)'
    routes = session.execute(text(sql), {'ids': list(route_ids or [])}).mappings().all()
    hints = {}
    for route in routes:
        full, short = places.keys(route['summit_name'])
        if full:
            hints[route['id']] = _Hint(
                full, short, route['elevation_max'] or None, None, ''
            )
    candidates = _candidates(session, list(hints.values())) if hints else None

    ids = [r['id'] for r in routes]
    manual = {
        (row.route_id, row.role): row.document_id
        for row in session.execute(
            text(
                f"""
                SELECT route_id, role, document_id
                FROM {schema}.partner_route_documents
                WHERE method = 'manual' AND route_id = ANY(:ids)"""  # nosec B608
            ),
            {'ids': ids},
        )
    }
    summits = {}
    for route in routes:
        if (route['id'], 'summit') in manual:
            summits[route['id']] = manual[(route['id'], 'summit')], 'manual', None
        elif route['id'] in hints:
            found = matches(hints[route['id']], candidates)
            summit = _summit(route, found)
            if summit:
                summits[route['id']] = summit
    c2c_routes = defaultdict(list)
    wanted = sorted({s[0] for s in summits.values()})
    if wanted:
        for row in session.execute(text(C2C_ROUTES_SQL), {'ids': wanted}).mappings():
            c2c_routes[row['waypoint_id']].append(row)

    rows = []
    for route in routes:
        rid = route['id']
        if rid in summits:
            document_id, method, score = summits[rid]
            rows.append((rid, 'summit', document_id, method, score))
            picked = pick_route(
                route['title'], route['activities'], c2c_routes[document_id]
            )
            if picked:
                rows.append((rid, 'route', picked[0], 'name', round(picked[1], 3)))
        if route['start_lon'] is not None:
            access = session.execute(
                text(ACCESS_SQL),
                {
                    'lon': route['start_lon'],
                    'lat': route['start_lat'],
                    'box': 2 * ACCESS_DISTANCE,
                    'distance': ACCESS_DISTANCE,
                    'limit': MAX_ACCESS,
                },
            )
            rows.extend(
                (rid, 'access', a.document_id, 'geom', round(a.dist, 1)) for a in access
            )

    session.execute(
        delete(PartnerRouteDocument).where(
            PartnerRouteDocument.route_id.in_(ids),
            PartnerRouteDocument.method != 'manual',
        )
    )
    # a manual match of the same role (or document) stays: no conflict wins
    values = [
        {'route_id': r, 'role': role, 'document_id': d, 'method': m, 'score': score}
        for r, role, d, m, score in rows
        if (r, role) not in manual or role == 'access'
    ]
    if values:
        session.execute(
            insert(PartnerRouteDocument).values(values).on_conflict_do_nothing()
        )
    counts = Counter(role for _, role, *_ in rows)
    log.info('Partner routes matched: %d routes, %s', len(routes), dict(counts))
    return counts


def main(argv=sys.argv):
    """Match all the partner routes again (the backfill)."""
    from c2corg_api.config import get_appsettings, setup_logging

    if len(argv) != 2:
        print(f'usage: {argv[0]} <config_uri>')
        sys.exit(1)
    setup_logging(argv[1])
    DBSession.configure(
        bind=engine_from_config(get_appsettings(argv[1]), 'sqlalchemy.')
    )
    with DBSession() as session:
        match_routes(session)
        session.commit()


if __name__ == '__main__':
    main()
