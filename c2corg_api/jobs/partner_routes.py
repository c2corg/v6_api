"""The routes of the partner sites: `partner_routes` and its waypoints.

The outings name their routes (`partner_outings.routes`: `{id, title, url?}`); this
module keeps one row for each of them, `(source, external_id)`, which the API
serves as a route of its own (views/partner_routes.py). It is written in the
transaction of the outings, after their upsert and the linking of their
waypoints (`store_routes`, called by the harvest and by the backfill), and
filled once for the outings stored before it existed (`fill_routes`, by
scripts/jobs/fill_partner_routes.py): the fill replays the stored outings
through the same code.

What a row holds, and where it comes from (a run reads many outings of a route:
`sightings`, newest outing first):

- the title, language and link of the newest outing that named it (an older
  outing, backfilled later, does not replace them: `title_date`), the union of
  the activities of its outings, the point of its newest outing;
- `facts`, keyed by the names of the c2c route fields (`partners/normalise.py`):
  what the site says of the route (`HarvestedRoute.facts`: skitour.fr topos,
  gulliver.it itineraries), over what the outing that followed the route alone
  says (`outing_facts`: its altitude, height difference, orientations and ski
  rating, to give the routes of the sites without a route page figures too), over
  nothing: while no site gave facts the newest outing leads, after that what is
  stored stays and the site's new facts lead. A fact the site stopped giving
  stays; a sighting without facts keeps them. The start the site gives is the
  point of the route (`geom`, `start`).

Its waypoints (`partner_route_waypoints`) have two producers:

- the places the site gives of the route (`facts.start`, `facts.summits`), found
  as the places of an outing are (jobs/partner_waypoints.py: `name`, `geom`,
  `name_geom`), replaced each time the route is read with facts;
- the links of the outings that followed the route alone (`outing`, the score is
  the number of outings that agree): an outing that went through two topos says
  nothing of which one reaches its summit. Derived again, in SQL, for the routes
  of each run.

Nothing is purged: a route stays when its outings are gone (`last_seen_at` lets
the API hide it later). The `manual` links are never replaced.
"""

import datetime
import logging
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import delete, func, null, select, text
from sqlalchemy.dialects.postgresql import insert

from c2corg_api.jobs.partner_locations import assign_areas
from c2corg_api.jobs.partner_waypoints import (
    Subject,
    replace_links,
    resolve_links,
)
from c2corg_api.models import schema
from c2corg_api.models.partner_outing import PartnerRoute, PartnerRouteWaypoint
from c2corg_api.partners import normalise
from c2corg_api.partners.model import HarvestedOuting, HarvestedPlace, HarvestedRoute
from c2corg_api.partners.sources import REGISTRY

log = logging.getLogger(__name__)

BATCH_SIZE = 200
URL_MAX_LENGTH = PartnerRoute.url.type.length
# the points of an outing that say where its route is: not the ones the job
# guessed (`summit_match`, `area_centroid`)
POINT_QUALITIES = ('start', 'summit', 'route')
# the links of a route that come from its own places, and are replaced as a whole
PLACE_METHODS = ('name', 'geom', 'name_geom')
FILL_BATCH = 1000


# the sightings of a run


@dataclass
class Sighting:
    """What a run saw of a route: the data of the newest outing that has each."""

    source: str
    external_id: str
    title: str
    title_date: datetime.date
    lang: str | None = None
    url: str | None = None
    activities: set[str] = field(default_factory=set)
    # what the site says (None: not read this run)
    facts: dict | None = None
    # what the outings that followed the route alone say, per fact the newest's
    outing_facts: dict = field(default_factory=dict)
    # (lon, lat, quality) of the newest outing that has a point
    point: tuple[float, float, str] | None = None

    @property
    def key(self):
        return self.source, self.external_id


def stored_url(source, route: HarvestedRoute):
    """Return the link to store with a route: only when the adapter cannot build it.

    The page of a route is built from its id by the adapter (`route_url`, also
    called by the API): only a source that cannot (gulliver.it, a gipfelbuch
    route keyed by its names) has the link stored.
    """
    build = getattr(REGISTRY.get(source), 'route_url', lambda _id: None)
    if not route.url or len(route.url) > URL_MAX_LENGTH or build(route.external_id):
        return None
    return route.url


def outing_facts(outing: HarvestedOuting):
    """Return the facts an outing says of its route, in c2c's vocabulary, or None."""
    return normalise.route_facts(
        {
            'elevation_max': outing.elevation_max,
            'height_diff_up': outing.height_diff_up,
            'orientations': outing.orientations,
            'ski_rating': outing.ski_rating_max,
            'ski_rating_min': outing.ski_rating_min,
        }
    )


def sightings(outings):
    """Return `{(source, external_id): Sighting}` of the routes the outings name."""
    found = {}
    # newest first: the first outing that has a datum is the one whose it is
    for outing in sorted(outings, key=lambda o: o.date, reverse=True):
        alone = len(outing.routes or ()) == 1
        point = _point(outing)
        for route in outing.routes or ():
            sighting = found.setdefault(
                (outing.source, route.external_id),
                Sighting(
                    outing.source,
                    route.external_id,
                    route.title,
                    outing.date,
                    lang=outing.lang,
                    url=stored_url(outing.source, route),
                ),
            )
            sighting.activities.update(outing.activities)
            sighting.facts = sighting.facts or (
                dict(route.facts) if route.facts else None
            )
            sighting.point = sighting.point or point
            if alone:
                # per fact: the newest outing that has it
                for key, value in (outing_facts(outing) or {}).items():
                    sighting.outing_facts.setdefault(key, value)
    return found


def _point(outing):
    located = outing.lon is not None and outing.lat is not None
    if located and outing.geom_quality in POINT_QUALITIES:
        return outing.lon, outing.lat, outing.geom_quality
    return None


def route_point(sighting: Sighting):
    """Return `(lon, lat, quality)` of a route: the site's start, else an outing's."""
    start = (sighting.facts or {}).get('start') or {}
    if 'lon' in start and 'lat' in start:
        return start['lon'], start['lat'], 'start'
    return sighting.point


def route_places(facts):
    """Return the places the site gives of a route: its summits, then its start."""
    places = [
        HarvestedPlace(
            'summit',
            name=p.get('name'),
            elevation=p.get('elevation'),
            lon=p.get('lon'),
            lat=p.get('lat'),
        )
        for p in facts.get('summits') or ()
    ]
    start = facts.get('start') or {}
    if 'lon' in start and 'lat' in start:
        places.append(HarvestedPlace('start', lon=start['lon'], lat=start['lat']))
    return tuple(places)


# the table


def merged_values(sighting: Sighting, stored, now):
    """Return the row of a route: what it was, with what a run saw of it.

    `stored` is the row as read (`_read`), None for a route not known yet.
    """
    newer = stored is None or sighting.title_date >= stored.title_date
    if newer:
        title, title_date, lang = sighting.title, sighting.title_date, sighting.lang
    else:
        title, title_date, lang = stored.title, stored.title_date, stored.lang
    lang = lang or (stored.lang if stored else None) or sighting.lang
    known = (stored.facts if stored else None) or {}
    # The facts of a route no site has spoken of are its outings': the newest
    # leads. Once the site did, what is stored (its facts, and what the outings
    # filled in then) stays; the site's new facts lead.
    outings_lead = newer and not (stored and stored.facts_fetched_at)
    facts = {**known, **sighting.outing_facts}
    if not outings_lead:
        facts = {**sighting.outing_facts, **known}
    facts.update(sighting.facts or {})
    activities = set(sighting.activities) | set(stored.activities if stored else ())
    point = route_point(sighting)
    if stored is not None and stored.geom_quality == 'start':
        # the start the site gave is the point of the route: no summit replaces it
        if not (point and point[2] == 'start'):
            point = None
    return {
        'source': sighting.source,
        'external_id': sighting.external_id,
        'title': title,
        'title_date': title_date,
        'lang': lang,
        'url': sighting.url or (stored.url if stored else None),
        'activities': sorted(activities),
        'facts': facts or None,
        'facts_fetched_at': now if sighting.facts else None,
        'geom': _geom(point),
        'geom_quality': point[2] if point else 'none',
        'last_seen_at': now,
        'first_seen_at': now,
    }


def _geom(point):
    if point is None:
        return null()
    return func.ST_Transform(
        func.ST_SetSRID(func.ST_MakePoint(point[0], point[1]), 4326), 3857
    )


def _read(session, found):
    """Return `{(source, external_id): row}` of the stored routes, locked."""
    columns = (
        PartnerRoute.source,
        PartnerRoute.external_id,
        PartnerRoute.title,
        PartnerRoute.title_date,
        PartnerRoute.lang,
        PartnerRoute.url,
        PartnerRoute.activities,
        PartnerRoute.facts,
        PartnerRoute.facts_fetched_at,
        PartnerRoute.geom_quality,
    )
    stored = {}
    # always in the same order: two runs (the harvest, the fill) never wait for
    # each other's rows in turn
    for source in sorted({s for s, _ in found}):
        ids = [e for s, e in found if s == source]
        rows = session.execute(
            select(*columns)
            .where(PartnerRoute.source == source, PartnerRoute.external_id.in_(ids))
            .order_by(PartnerRoute.external_id)
            .with_for_update()
        )
        stored.update({(row.source, row.external_id): row for row in rows})
    return stored


def upsert_routes(session, found, now):
    """Insert or update the routes `found` (`sightings`); return `{key: id}`.

    One row per `(source, external_id)`, keeping its id and `first_seen_at`.
    `licence` is the one of the facts the adapter reads (`ROUTE_LICENCE`). Does
    not commit.
    """
    stored = _read(session, found)
    rows = []
    for key, sighting in sorted(found.items()):
        row = merged_values(sighting, stored.get(key), now)
        adapter = REGISTRY.get(sighting.source)
        if sighting.facts:
            row['licence'] = getattr(adapter, 'ROUTE_LICENCE', None)
        rows.append(row)
    # the keys of every row of a statement are the same
    for row in rows:
        row.setdefault('licence', None)
    table = PartnerRoute.__table__
    ids = {}
    for start in range(0, len(rows), BATCH_SIZE):
        statement = insert(PartnerRoute).values(rows[start : start + BATCH_SIZE])
        new = statement.excluded
        # `merged_values` merged the stored values already; what the run did not
        # read (licence, facts date, point) stays
        update = {
            name: new[name]
            for name in (
                'title',
                'title_date',
                'lang',
                'url',
                'activities',
                'facts',
                'last_seen_at',
            )
        }
        update['licence'] = func.coalesce(new.licence, table.c.licence)
        update['facts_fetched_at'] = func.coalesce(
            new.facts_fetched_at, table.c.facts_fetched_at
        )
        update['geom'] = func.coalesce(new.geom, table.c.geom)
        update['geom_quality'] = func.coalesce(
            func.nullif(new.geom_quality, 'none'), table.c.geom_quality
        )
        statement = statement.on_conflict_do_update(
            constraint='uq_partner_routes_source_external_id', set_=update
        ).returning(PartnerRoute.id, PartnerRoute.source, PartnerRoute.external_id)
        for row in session.execute(statement):
            ids[row.source, row.external_id] = row.id
    return ids


# the waypoints


# the links the outings that followed a route alone have, for the routes `:ids`:
# `position` is the lowest, `score` the number
# of outings that agree. The outings are found by the index of `routes`
# (containment), a route they follow alone has one entry
OUTING_LINKS_SQL = f"""
    INSERT INTO {schema}.partner_route_waypoints
        (route_id, document_id, role, position, method, score)
    SELECT r.id, pw.document_id, pw.role, MIN(pw.position), 'outing',
           COUNT(DISTINCT p.id)
    FROM {schema}.partner_routes r
    JOIN {schema}.partner_outings p
      ON p.source = r.source
     AND p.routes @> jsonb_build_array(jsonb_build_object('id', r.external_id))
     AND CASE WHEN jsonb_typeof(p.routes) = 'array'
              THEN jsonb_array_length(p.routes) END = 1
    JOIN {schema}.partner_outing_waypoints pw ON pw.outing_id = p.id
    WHERE r.id = ANY(CAST(:ids AS integer[]))
    GROUP BY r.id, pw.document_id, pw.role
    ON CONFLICT DO NOTHING"""  # nosec B608 (constant SQL, values bound)


def link_route_waypoints(session, lookups, found, ids):
    """Link the routes `ids` to the c2c waypoints; return a Counter by role.

    Their own places first (the routes whose facts were read this run: their links
    of that kind are replaced), then those of their outings, which only add what
    is missing. Does not commit; writes the lookups.
    """
    route_ids = sorted(ids.values())
    if not route_ids:
        return Counter()
    session.execute(
        delete(PartnerRouteWaypoint).where(
            PartnerRouteWaypoint.route_id.in_(route_ids),
            PartnerRouteWaypoint.method == 'outing',
        )
    )
    subjects = [
        Subject(
            ids[key],
            tuple(sorted(sighting.activities)),
            None,
            route_places(sighting.facts),
        )
        for key, sighting in found.items()
        if sighting.facts is not None and key in ids
    ]
    counts = Counter()
    if subjects:
        counts = replace_links(
            session,
            PartnerRouteWaypoint,
            'route_id',
            resolve_links(session, lookups, subjects),
            replaced_methods=PLACE_METHODS,
        )
    derive_outing_links(session, route_ids)
    log.info('Partner route waypoints: %d routes, %s', len(route_ids), dict(counts))
    return counts


def derive_outing_links(session, route_ids):
    """Add the links of the outings that followed the routes `route_ids` alone.

    A link already there (a place of the route, a manual one) stays. Does not
    commit.
    """
    session.execute(text(OUTING_LINKS_SQL), {'ids': list(route_ids)})


# the entry points


def store_routes(session, lookups, outings, now):
    """Write the routes the outings name, their areas and waypoints; return their ids.

    `outings` are stored ones (the links of their waypoints are written: see
    `partner_waypoints.link_waypoints`). Does not commit.
    """
    found = sightings(outings)
    if not found:
        return []
    ids = upsert_routes(session, found, now)
    assign_areas(session, list(ids.values()), PartnerRoute)
    link_route_waypoints(session, lookups, found, ids)
    return list(ids.values())


# the outings and the routes they name are read as `HarvestedOuting`s: the fill
_OUTING_ROWS_SQL = f"""
    SELECT p.id, p.source, p.external_id, p.url, p.title, p.lang, p.date,
           p.activities::text[] AS activities, p.routes,
           p.elevation_max::integer AS elevation_max,
           p.height_diff_up::integer AS height_diff_up,
           p.orientations::text[] AS orientations,
           p.ski_rating_min::text AS ski_rating_min,
           p.ski_rating_max::text AS ski_rating_max,
           p.geom_quality,
           ST_X(ST_Transform(p.geom, 4326)) AS lon,
           ST_Y(ST_Transform(p.geom, 4326)) AS lat
    FROM {schema}.partner_outings p
    WHERE p.id > :after
      AND CASE WHEN jsonb_typeof(p.routes) = 'array'
               THEN jsonb_array_length(p.routes) END > 0
    ORDER BY p.id
    LIMIT :limit"""  # nosec B608 (constant SQL, values bound)


def _stored_outing(row):
    """Return the `HarvestedOuting` of a stored outing, with the routes it names."""
    routes = tuple(
        HarvestedRoute(str(entry['id']), entry['title'], url=entry.get('url'))
        for entry in row.routes
        if isinstance(entry, dict) and entry.get('id') and entry.get('title')
    )
    return HarvestedOuting(
        source=row.source,
        external_id=row.external_id,
        url=row.url,
        title=row.title,
        date=row.date,
        activities=tuple(row.activities),
        lang=row.lang,
        elevation_max=row.elevation_max,
        height_diff_up=row.height_diff_up,
        orientations=tuple(row.orientations or ()),
        ski_rating_min=row.ski_rating_min,
        ski_rating_max=row.ski_rating_max,
        lon=row.lon,
        lat=row.lat,
        geom_quality=row.geom_quality,
        routes=routes,
    )


def replay_batch(session, now, after=0, limit=FILL_BATCH):
    """Store the routes of the next `limit` stored outings that name some.

    Those after the outing id `after`. Returns `(last outing id, route ids)`,
    `(None, [])` when there is none left. Does not commit.
    """
    rows = session.execute(
        text(_OUTING_ROWS_SQL), {'after': after, 'limit': limit}
    ).all()
    if not rows:
        return None, []
    ids = store_routes(session, None, [_stored_outing(row) for row in rows], now)
    return rows[-1].id, ids


def fill_routes(session, now, batch=FILL_BATCH, progress=None):
    """Write the routes the stored outings name, as the harvest would have.

    Replays the outings, a batch at a time (committed), through `store_routes`:
    safe to run again, and while the harvest runs (the rows are locked). The facts
    of the sites arrive with the next runs that read them. Returns the number of
    routes written.
    """
    after, written = 0, set()
    while True:
        last, ids = replay_batch(session, now, after, batch)
        if last is None:
            return len(written)
        session.commit()
        after = last
        written.update(ids)
        if progress:
            progress(f'outing {after}: {len(written)} routes')
