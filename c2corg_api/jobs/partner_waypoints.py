"""Link the partner outings and routes to the c2c waypoints they pass by.

`partner_outing_waypoints`, written in the same transaction as the outings
(`link_waypoints(session, lookups, outings)`, after their upsert), and
`partner_route_waypoints` for the routes (`link_route_waypoints`, in
jobs/partner_routes.py): both resolve the places of a `Subject` (`resolve_links`)
and replace its links (`replace_links`). There is no backfill: the places of an
outing are not stored, so the outings are linked when a run reads them. The rules
and the cost are in docs/partner-outings.md.

The places of an outing (`places_of`) are the ones the adapter gives
(`HarvestedOuting.places`), else those derived from the hints every adapter
fills: the summit (`summit_name`, `elevation_max`, the point when its quality is
`summit`) and the start (the point when its quality is `start`).

- `summit`: a c2c summit or pass of the same folded name and altitude
  (`partner_locations.matches`). With a point: the one within `SUMMIT_DISTANCE`
  (`name_geom`, the score is the distance in metres), when several the nearest
  within `GEOM_DISTANCE` (`geom`). Without a point: the name alone, when exactly
  one waypoint has it (`name`); when several do, the only one within
  `NEAR_DISTANCE` of the start of the outing (`name_geom`, the score is the
  distance to the start).
- `start`: the nearest `access` waypoint within `ACCESS_DISTANCE` (`geom`).
- a climbing outing (`CRAG_TYPES`) with a start and no summit found: the point of
  the partner is the crag (gulliver.it), so the nearest summit, climbing site or
  icefall within `CRAG_DISTANCE` of it is its summit (`geom`).

A redirected waypoint is never linked, a place that matches nothing leaves no
link. The links of an outing are REPLACED every time the run read its places
(`places_of` None: not read, the links stay); the `manual` ones never are.
What a place matches is cached in `partner_lookups` (`link:summit:...`,
`link:start:<lon>,<lat>`; misses too, expiring with the other lookups).
"""

import logging
import math
from collections import Counter
from collections.abc import Hashable
from dataclasses import dataclass
from typing import NamedTuple

from sqlalchemy import delete, select, text
from sqlalchemy.dialects.postgresql import insert

from c2corg_api.jobs.partner_locations import _candidates, _Hint, matches
from c2corg_api.models import schema
from c2corg_api.models.partner_outing import PartnerOuting, PartnerOutingWaypoint
from c2corg_api.partners import places, region_map
from c2corg_api.partners.model import HarvestedPlace

log = logging.getLogger(__name__)

SUMMIT_DISTANCE = 500  # metres
GEOM_DISTANCE = 300  # metres
ACCESS_DISTANCE = 300  # metres
NEAR_DISTANCE = 20000  # metres, from the start to the summit of an outing
CRAG_DISTANCE = 300  # metres
# the waypoints a climbing outing starting at a crag is at, by activity
CRAG_TYPES = {
    'rock_climbing': ('climbing_outdoor', 'summit'),
    'ice_climbing': ('waterfall',),
}

# the c2c waypoints of type access near a point, with their distance in metres:
# the box (EPSG:3857 units, a metre is up to 2 of them below 60 N) uses the
# GiST index, the geography gives the distance
NEAREST_SQL = f"""
    SELECT w.document_id, d.dist
    FROM {schema}.waypoints w
    JOIN {schema}.documents doc
      ON doc.document_id = w.document_id AND doc.redirects_to IS NULL
    JOIN {schema}.documents_geometries g ON g.document_id = w.document_id
    CROSS JOIN LATERAL (SELECT ST_Distance(
        ST_Transform(g.geom, 4326)::geography,
        ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography) AS dist) d
    WHERE w.waypoint_type::text = ANY(CAST(:types AS text[]))
      AND g.geom && ST_Expand(
          ST_Transform(ST_SetSRID(ST_MakePoint(:lon, :lat), 4326), 3857), :box)
      AND d.dist <= :distance
    ORDER BY d.dist, w.document_id
    LIMIT 1"""  # nosec B608 (constant SQL, values bound)


@dataclass(frozen=True, slots=True)
class Subject:
    """What is linked to waypoints: an outing or a route, and the places it has.

    `key` is the caller's (the id of the stored row). `places` as `places_of`.
    """

    key: Hashable
    activities: tuple[str, ...]
    country: str | None
    places: tuple[HarvestedPlace, ...]


class Link(NamedTuple):
    """A link found: the waypoint, the part it plays, how it was found."""

    document_id: int
    role: str
    position: int
    method: str
    score: float | None


def _distance(lon1, lat1, lon2, lat2):
    """Return the distance in metres between two WGS 84 points (haversine)."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371000 * math.asin(math.sqrt(a))


def places_of(outing):
    """Return the places of an outing, `()` when it has none, None when unknown.

    The places the adapter gave; else the ones the hints of the outing say. None
    (not `()`): the stored links stay, as nothing was read that tells otherwise.
    """
    if outing.places is not None:
        return outing.places
    derived = []
    located = outing.lon is not None and outing.lat is not None
    if outing.summit_name:
        point = located and outing.geom_quality == 'summit'
        derived.append(
            HarvestedPlace(
                'summit',
                name=outing.summit_name,
                elevation=outing.elevation_max or None,
                lon=outing.lon if point else None,
                lat=outing.lat if point else None,
            )
        )
    if located and outing.geom_quality == 'start':
        derived.append(HarvestedPlace('start', lon=outing.lon, lat=outing.lat))
    return tuple(derived) or None


def _hint(subject, place):
    full, short = places.keys(place.name)
    if not full:
        return None
    country = (subject.country or '').strip().upper()
    return _Hint(
        full,
        short,
        place.elevation or None,
        region_map.country_area(country),
        country,
    )


def _pick_summit(place, found, start=None):
    """Return `(document_id, method, score)` of the waypoint of a summit, or None.

    `start`: the start place of the outing, which tells apart the waypoints of
    one name when the summit has no point.
    """
    if place.lon is not None:
        near = sorted(
            (_distance(place.lon, place.lat, r['lon'], r['lat']), r['waypoint_id'])
            for r in found
        )
        within = [n for n in near if n[0] <= SUMMIT_DISTANCE]
        if len(within) == 1:
            return within[0][1], 'name_geom', round(within[0][0], 1)
        if within and within[0][0] <= GEOM_DISTANCE:
            return within[0][1], 'geom', round(within[0][0], 1)
        return None
    if len(found) == 1:
        return found[0]['waypoint_id'], 'name', None
    if start is not None:
        near = [
            (distance, r['waypoint_id'])
            for r in found
            if r['lon'] is not None
            and (distance := _distance(start.lon, start.lat, r['lon'], r['lat']))
            <= NEAR_DISTANCE
        ]
        if len(near) == 1:
            return near[0][1], 'name_geom', round(near[0][0], 1)
    return None


def _summit_matches(session, lookups, hints):
    """Return `{hint: [{'waypoint_id', 'lon', 'lat'}]}`, from the cache or one scan.

    The uncached hints share one scan of the titles (`_candidates`); each result
    is cached (`link:summit:...`, none too), so an outing read again with the
    same places costs no scan.
    """
    found = {}
    missing = []
    for hint in hints:
        cached = lookups.get(hint.link_key)
        if cached is not None:
            found[hint] = cached['matches']
        else:
            missing.append(hint)
    if missing:
        candidates = _candidates(session, missing)
        for hint in missing:
            rows = [
                {k: row[k] for k in ('waypoint_id', 'lon', 'lat')}
                for row in matches(hint, candidates)
            ]
            found[hint] = rows
            lookups.put(hint.link_key, {'matches': rows})
    return found


def _pick_start(session, lookups, place):
    """Return `(document_id, 'geom', distance)` of the access of a start, or None.

    Cached by the point (`link:start:...`, none too).
    """
    key = f'link:start:{place.lon!r},{place.lat!r}'
    return _pick_nearest(session, lookups, key, place, ('access',), ACCESS_DISTANCE)


def _pick_crag(session, lookups, subject, start):
    """Return `(document_id, 'geom', distance)` of the crag of a climbing start."""
    types = sorted({t for a in subject.activities or () for t in CRAG_TYPES.get(a, ())})
    if not types or start is None:
        return None
    key = f'link:crag:{",".join(types)}:{start.lon!r},{start.lat!r}'
    return _pick_nearest(session, lookups, key, start, types, CRAG_DISTANCE)


def _pick_nearest(session, lookups, key, place, types, distance):
    """Return `(document_id, 'geom', distance)`: the nearest of `types`, or None.

    Cached under `key` (none too).
    """
    cached = lookups.get(key)
    if cached is None:
        cached = _nearest(session, place, types, distance)
        lookups.put(key, cached)
    if cached['document_id'] is None:
        return None
    return cached['document_id'], 'geom', round(cached['dist'], 1)


def _nearest(session, place, types, distance):
    row = session.execute(
        text(NEAREST_SQL),
        {
            'lon': place.lon,
            'lat': place.lat,
            'types': list(types),
            'box': 2 * distance,
            'distance': distance,
        },
    ).first()
    return (
        {'document_id': row.document_id, 'dist': row.dist}
        if row
        else {'document_id': None}
    )


def resolve_links(session, lookups, subjects):
    """Return `{subject key: [Link]}`: the waypoints the places of the subjects match.

    A subject with no place that matches gets an empty list (its links are then
    cleared by `replace_links`). Writes the lookups, never the links.
    """
    hints = {}
    for subject in subjects:
        for place in subject.places:
            if place.role == 'summit':
                hint = _hint(subject, place)
                if hint is not None:
                    hints[hint] = None
    summits = _summit_matches(session, lookups, list(hints))

    result = {}
    for subject in subjects:
        links = result.setdefault(subject.key, [])
        # `position` is the rank of the place among the places of its role in the
        # order of the source, the ones that matched no waypoint counted too:
        # gaps are fine, the order is what is kept (never "n-th link")
        positions = Counter()
        start = next(
            (p for p in subject.places if p.role == 'start' and p.lon is not None),
            None,
        )
        for place in subject.places:
            found = None
            if place.role == 'summit':
                hint = _hint(subject, place)
                if hint is not None:
                    found = _pick_summit(place, summits[hint], start)
            elif place.role == 'start' and place.lon is not None:
                found = _pick_start(session, lookups, place)
            if found:
                links.append(
                    Link(found[0], place.role, positions[place.role], *found[1:])
                )
            positions[place.role] += 1
        if not any(link.role == 'summit' for link in links):
            found = _pick_crag(session, lookups, subject, start)
            if found:
                links.append(Link(found[0], 'summit', positions['summit'], *found[1:]))
    return result


def replace_links(session, model, owner, links, replaced_methods=None):
    """Replace the links of the owners `links` (`{id: [Link]}`) in the table `model`.

    `owner` is the name of the column of the owner (`outing_id`, `route_id`).
    The `manual` links are never replaced; with `replaced_methods`, only the
    links of those methods are. A waypoint twice for a role (two summits named
    alike): the first stays, and a link that stays (a manual one) too. Returns a
    Counter by role of the rows really written, not of the links found.
    """
    column = getattr(model, owner)
    kept = model.method != 'manual'
    if replaced_methods is not None:
        kept = model.method.in_(replaced_methods)
    session.execute(delete(model).where(column.in_(list(links)), kept))
    values = [
        {owner: owner_id, **link._asdict()}
        for owner_id, owner_links in links.items()
        for link in owner_links
    ]
    inserted = []
    if values:
        inserted = (
            session.execute(
                insert(model)
                .values(values)
                .on_conflict_do_nothing()
                .returning(model.role)
            )
            .scalars()
            .all()
        )
    return Counter(inserted)


def link_waypoints(session, lookups, outings):
    """Link the outings to the c2c waypoints; return a Counter by role.

    `outings` are stored ones (their row exists: `(source, external_id)`). The
    non-manual links of those whose places were read are replaced. Does not
    commit; writes the lookups.
    """
    read = [(o, p) for o in outings if (p := places_of(o)) is not None]
    if not read:
        return Counter()
    ids = _outing_ids(session, [o for o, _ in read])
    subjects = [
        Subject(ids[o.source, o.external_id], o.activities, o.country, p)
        for o, p in read
        if (o.source, o.external_id) in ids
    ]
    counts = replace_links(
        session,
        PartnerOutingWaypoint,
        'outing_id',
        resolve_links(session, lookups, subjects),
    )
    log.info('Partner waypoints: %d outings, %s', len(subjects), dict(counts))
    return counts


def _outing_ids(session, outings):
    """Return {(source, external_id): id} of stored outings."""
    ids = {}
    by_source = {}
    for o in outings:
        by_source.setdefault(o.source, []).append(o.external_id)
    for source, external_ids in by_source.items():
        for row in session.execute(
            select(PartnerOuting.id, PartnerOuting.external_id).where(
                PartnerOuting.source == source,
                PartnerOuting.external_id.in_(external_ids),
            )
        ):
            ids[(source, row.external_id)] = row.id
    return ids
