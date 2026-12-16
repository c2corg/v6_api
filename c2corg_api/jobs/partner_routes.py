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
`sightings`, newest outing first). Every datum is dated, so that an older outing
(backfilled later, or replayed by the fill) never replaces a newer one:

- the title, language and link of the newest outing that named it (`title_date`),
  the union of the activities of its outings;
- the point: the start the site gives, else the point of the newest outing that
  has one (`geom_date`); a start is never replaced by a summit;
- `facts`: what the site says of the route (`HarvestedRoute.facts`: skitour.fr
  topos, gulliver.it itineraries), keyed by the names of the c2c route fields
  (`partners/normalise.py`). A new reading replaces the keys it has and keeps the
  others;
- `outing_facts`: what the outings that followed the route alone say (their
  altitude, height difference, orientations and ski rating, to give the routes of
  the sites without a route page figures too), the newest outing leading
  (`outing_facts_date`) and the others filling in. The API serves them under the
  site's facts.

The rows are merged by the upsert itself (`_merge`), in SQL: two runs that meet
on a new route (the harvest and the fill, two harvests) cannot overwrite each
other's data.

Its waypoints (`partner_route_waypoints`) have two producers:

- the places the site gives of the route (`facts.start`, `facts.summits`), found
  as the places of an outing are (jobs/partner_waypoints.py: `name`, `geom`,
  `name_geom`), replaced each time the route is read with facts;
- the links of the outings that followed the route alone (`outing`, the score is
  the number of outings that agree): an outing that went through two topos says
  nothing of which one reaches its summit. Derived again, in SQL, for the routes
  of each run (`derive_outing_links`), and for all of them when the outings are
  purged (`refresh_routes`).

Nothing is purged: a route stays when its outings are gone (`last_seen_at` lets
the API hide it later). The `manual` links are never replaced.
"""

import datetime
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple

from sqlalchemy import (
    and_,
    case,
    delete,
    func,
    literal_column,
    null,
    or_,
    select,
    text,
    tuple_,
)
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
# the routes whose links are derived again in one statement
LINK_CHUNK = 1000


# the sightings of a run


class Point(NamedTuple):
    """Where a route is: WGS 84, a quality of `POINT_QUALITIES`, the date it is of."""

    lon: float
    lat: float
    quality: str
    date: datetime.date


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
    # what the outings that followed the route alone say, per fact the newest's,
    # and the date of the newest of those outings
    outing_facts: dict = field(default_factory=dict)
    outing_facts_date: datetime.date | None = None
    # the point of the newest outing that has one
    point: Point | None = None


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
            if alone and (said := outing_facts(outing)):
                # per fact: the newest outing that has it
                sighting.outing_facts_date = sighting.outing_facts_date or outing.date
                for key, value in said.items():
                    sighting.outing_facts.setdefault(key, value)
    return found


def _point(outing):
    located = outing.lon is not None and outing.lat is not None
    if located and outing.geom_quality in POINT_QUALITIES:
        return Point(outing.lon, outing.lat, outing.geom_quality, outing.date)
    return None


def route_point(sighting: Sighting):
    """Return the `Point` of a route: the site's start, else an outing's, or None."""
    start = (sighting.facts or {}).get('start') or {}
    if 'lon' in start and 'lat' in start:
        return Point(start['lon'], start['lat'], 'start', sighting.title_date)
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


def route_row(sighting: Sighting, now):
    """Return the row a run saw of a route, to be merged into the stored one."""
    point = route_point(sighting)
    return {
        'source': sighting.source,
        'external_id': sighting.external_id,
        'title': sighting.title,
        'title_date': sighting.title_date,
        'lang': sighting.lang,
        'url': sighting.url,
        'activities': sorted(sighting.activities),
        # SQL NULL, not the JSON `null`, which the merge would take for a value
        'facts': sighting.facts or null(),
        'outing_facts': sighting.outing_facts or null(),
        'outing_facts_date': sighting.outing_facts_date,
        'facts_fetched_at': now if sighting.facts else None,
        # `licence` is the one of the facts the adapter reads (`ROUTE_LICENCE`)
        'licence': getattr(REGISTRY.get(sighting.source), 'ROUTE_LICENCE', None)
        if sighting.facts
        else None,
        'geom': _geom(point),
        'geom_quality': point.quality if point else 'none',
        'geom_date': point.date if point else None,
        'last_seen_at': now,
        'first_seen_at': now,
    }


def _geom(point):
    if point is None:
        return null()
    return func.ST_Transform(
        func.ST_SetSRID(func.ST_MakePoint(point.lon, point.lat), 4326), 3857
    )


_EMPTY = literal_column("'{}'::jsonb")


def _merge(statement):
    """Return the `SET` of the upsert: the stored row merged with the one `excluded`.

    Done by the database, on the row the statement locks: what a concurrent run
    wrote meanwhile is merged, never overwritten.
    """
    old, new = PartnerRoute.__table__.c, statement.excluded
    newer = new.title_date >= old.title_date
    # a point replaces the stored one when it is a start (the site's, the best),
    # or newer, unless the stored one is a start
    takes_point = and_(
        new.geom.is_not(None),
        or_(
            old.geom.is_(None),
            new.geom_quality == 'start',
            and_(
                old.geom_quality != 'start',
                new.geom_date >= func.coalesce(old.geom_date, new.geom_date),
            ),
        ),
    )
    return {
        'title': case((newer, new.title), else_=old.title),
        'title_date': func.greatest(old.title_date, new.title_date),
        'lang': case(
            (newer, func.coalesce(new.lang, old.lang)),
            else_=func.coalesce(old.lang, new.lang),
        ),
        'url': func.coalesce(new.url, old.url),
        'activities': literal_column(
            'ARRAY(SELECT a FROM unnest(partner_routes.activities '
            '|| excluded.activities) AS a GROUP BY a ORDER BY a::text)'
        ),
        # the keys the site gave now lead, the others stay
        'facts': func.nullif(
            func.coalesce(old.facts, _EMPTY).op('||')(func.coalesce(new.facts, _EMPTY)),
            _EMPTY,
        ),
        # the facts of the newest outing lead, the others of the older fill in
        'outing_facts': case(
            (new.outing_facts.is_(None), old.outing_facts),
            (old.outing_facts.is_(None), new.outing_facts),
            (
                new.outing_facts_date >= old.outing_facts_date,
                old.outing_facts.op('||')(new.outing_facts),
            ),
            else_=new.outing_facts.op('||')(old.outing_facts),
        ),
        'outing_facts_date': func.greatest(
            old.outing_facts_date, new.outing_facts_date
        ),
        'licence': func.coalesce(new.licence, old.licence),
        'facts_fetched_at': func.greatest(old.facts_fetched_at, new.facts_fetched_at),
        'geom': case((takes_point, new.geom), else_=old.geom),
        'geom_quality': case((takes_point, new.geom_quality), else_=old.geom_quality),
        'geom_date': case((takes_point, new.geom_date), else_=old.geom_date),
        'last_seen_at': func.greatest(old.last_seen_at, new.last_seen_at),
    }


def upsert_routes(session, found, now):
    """Insert or merge the routes `found` (`sightings`); return `{key: id}`.

    One row per `(source, external_id)`, keeping its id and `first_seen_at`; the
    rows go in a fixed order, so that two runs never wait for each other's rows in
    turn. Does not commit.
    """
    rows = [route_row(sighting, now) for _, sighting in sorted(found.items())]
    ids = {}
    for start in range(0, len(rows), BATCH_SIZE):
        statement = insert(PartnerRoute).values(rows[start : start + BATCH_SIZE])
        statement = statement.on_conflict_do_update(
            constraint='uq_partner_routes_source_external_id',
            set_=_merge(statement),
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
    """Link the routes whose facts were read to the c2c waypoints of their places.

    The links of that kind (`PLACE_METHODS`) of those routes are replaced; returns
    a Counter by role. Does not commit; writes the lookups.
    """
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
    if not subjects:
        return Counter()
    counts = replace_links(
        session,
        PartnerRouteWaypoint,
        'route_id',
        resolve_links(session, lookups, subjects),
        replaced_methods=PLACE_METHODS,
    )
    log.info('Partner route waypoints: %d routes, %s', len(subjects), dict(counts))
    return counts


def clear_outing_links(session, route_ids):
    """Delete the links the outings gave to the routes `route_ids`. Does not commit."""
    session.execute(
        delete(PartnerRouteWaypoint).where(
            PartnerRouteWaypoint.route_id.in_(route_ids),
            PartnerRouteWaypoint.method == 'outing',
        )
    )


def derive_outing_links(session, route_ids):
    """Add the links of the outings that followed the routes `route_ids` alone.

    A link already there (a place of the route, a manual one) stays. Does not
    commit.
    """
    session.execute(text(OUTING_LINKS_SQL), {'ids': list(route_ids)})


def rederive_outing_links(session, route_ids, chunk=LINK_CHUNK):
    """Derive the outing links of the routes again, `chunk` of them at a time.

    For what no run of the harvest sees: the routes of the outings that changed
    or were purged, the routes the fill wrote. Does not commit.
    """
    route_ids = list(route_ids)
    for start in range(0, len(route_ids), chunk):
        ids = route_ids[start : start + chunk]
        clear_outing_links(session, ids)
        derive_outing_links(session, ids)


def route_ids_by_key(session, keys):
    """Return the ids of the stored routes `(source, external_id)` in `keys`."""
    keys = list(keys)
    if not keys:
        return []
    return session.scalars(
        select(PartnerRoute.id).where(
            tuple_(PartnerRoute.source, PartnerRoute.external_id).in_(keys)
        )
    ).all()


def refresh_routes(session):
    """Recompute what depends on other tables, for every route: areas, links.

    After the outings were purged (their links and counts are gone) or the areas
    edited. Does not commit.
    """
    assign_areas(session, None, PartnerRoute)
    rederive_outing_links(session, session.scalars(select(PartnerRoute.id)).all())


# the entry points


def store_routes(session, lookups, outings, now, outing_links=True):
    """Write the routes the outings name, their areas and waypoints; return their ids.

    `outings` are stored ones (the links of their waypoints are written: see
    `partner_waypoints.link_waypoints`). `outing_links` False leaves the links the
    outings give to the caller (the fill derives them once, at the end). Does not
    commit.
    """
    found = sightings(outings)
    if not found:
        return []
    ids = list(upsert_routes(session, found, now).items())
    route_ids = [route_id for _, route_id in ids]
    assign_areas(session, route_ids, PartnerRoute)
    if outing_links:
        clear_outing_links(session, route_ids)
    link_route_waypoints(session, lookups, found, dict(ids))
    if outing_links:
        derive_outing_links(session, route_ids)
    return route_ids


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
      AND (CAST(:source AS text) IS NULL OR p.source = :source)
      AND CASE WHEN jsonb_typeof(p.routes) = 'array'
               THEN jsonb_array_length(p.routes) END > 0
    ORDER BY p.id
    LIMIT :limit"""  # nosec B608 (constant SQL, values bound)


def _stored_outing(row, route_facts=None):
    """Return the `HarvestedOuting` of a stored outing, with the routes it names.

    `route_facts(row, route id)`, when given (`row`: the stored outing), returns
    the facts of the site for a route (or None), read from what was cached of it.
    """
    routes = tuple(
        HarvestedRoute(
            str(entry['id']),
            entry['title'],
            url=entry.get('url'),
            facts=route_facts(row, str(entry['id'])) if route_facts else None,
        )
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


def replay_batch(
    session,
    now,
    after=0,
    limit=FILL_BATCH,
    outing_links=True,
    source=None,
    lookups=None,
    route_facts=None,
):
    """Store the routes of the next `limit` stored outings that name some.

    Those after the outing id `after`, of one `source` or all. `lookups` is the
    cache the places of the routes are matched with, `route_facts` gives the facts
    of a route (see `_stored_outing`): both None for the plain fill. Returns
    `(last outing id, route ids)`, `(None, [])` when there is none left.
    `outing_links` False leaves the links the outings give to the routes to the
    caller (`rederive_outing_links`: the fill does it once for all the batches).
    Does not commit.
    """
    rows = session.execute(
        text(_OUTING_ROWS_SQL), {'after': after, 'limit': limit, 'source': source}
    ).all()
    if not rows:
        return None, []
    outings = [_stored_outing(row, route_facts) for row in rows]
    ids = store_routes(session, lookups, outings, now, outing_links=outing_links)
    return rows[-1].id, ids


def fill_routes(session, now, batch=FILL_BATCH, progress=None):
    """Write the routes the stored outings name, as the harvest would have.

    Replays the outings, a batch at a time (committed), through `store_routes`,
    then derives the links of the routes once. Safe to run again, and while the
    harvest runs (the upsert merges, it never overwrites). The facts of the sites
    arrive with the next runs that read them. Returns the number of routes
    written.
    """
    after, written = 0, set()
    while True:
        last, ids = replay_batch(session, now, after, batch, outing_links=False)
        if last is None:
            break
        session.commit()
        after = last
        written.update(ids)
        if progress:
            progress(f'outing {after}: {len(written)} routes')
    rederive_outing_links(session, sorted(written))
    session.commit()
    return len(written)
