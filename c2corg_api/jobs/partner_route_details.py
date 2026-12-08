"""The details of the partner routes: a slow phase of a harvest run.

What a listing gives of a route (id, name, sometimes a point) is not enough to
filter and match it. After the outings and their routes are stored, a few routes
of a source get their own page read, as the GPX tracks (`partner_tracks`): at
most `partners.route_details_per_run` pages (3 by default, 0 turns the phase
off; the adapter can lower it: `ROUTE_DETAILS_PER_RUN`), one every
`partners.route_details_interval_seconds` (10 s at least), with a transport and
a request budget of their own, so a slow page never makes the source `down`.

The routes never read come first, the ones with the newest outing first, then
the `failed` ones, tried again after 1, 2, 4... hours, at most MAX_ATTEMPTS
times. A page that is not usable (404, nothing read) is `invalid`. A block (403,
challenge) stops the phase for this run.

An adapter with a page for its routes has `route_details_url(external_id, url)`
(None: no page for this route) and `parse_route_details(markup)` (a dict of
`lon`, `lat` (the summit), `elevation_max`, `summit_name`; None when nothing is
read). What is read overwrites what the listing gave, never with a missing
value. gulliver.it has no phase: its route lookup is read with its outings.
Older routes are filled by more runs, or a bigger budget.
"""

import logging
from pathlib import Path

from sqlalchemy import text

from c2corg_api.jobs.partner_tracks import MIN_INTERVAL_S, TIMEOUT_S
from c2corg_api.models import schema
from c2corg_api.partners.adapter import SourceBlocked, SourceDown
from c2corg_api.partners.model import RateLimit
from c2corg_api.partners.transport import FixtureTransport, HttpTransport

log = logging.getLogger(__name__)

DEFAULT_PER_RUN = 3
MAX_ATTEMPTS = 4
MAX_BYTES = 2_000_000
# the fixtures of a source: `<fixtures>/<source>_route_details/`
FIXTURES_SUFFIX = '_route_details'


def _setting(settings, name, default, cast):
    value = str(settings.get(f'partners.route_details_{name}', '') or '').strip()
    return cast(value) if value else default


def per_run(settings, adapter_cls):
    """Return the pages a run reads: the setting, at most the adapter's own."""
    wanted = max(_setting(settings, 'per_run', DEFAULT_PER_RUN, int), 0)
    return min(wanted, getattr(adapter_cls, 'ROUTE_DETAILS_PER_RUN', wanted))


def details_transport(adapter_cls, settings, fixtures_dir=None):
    """Return the transport of the phase, or None (no phase for this source)."""
    count = per_run(settings, adapter_cls)
    if count == 0 or not hasattr(adapter_cls, 'parse_route_details'):
        return None
    interval = max(
        _setting(settings, 'interval_seconds', MIN_INTERVAL_S, float), MIN_INTERVAL_S
    )
    rate = RateLimit(interval, count, TIMEOUT_S)
    if str(settings.get('partners.transport') or 'http').strip().lower() == 'http':
        return HttpTransport(rate, max_bytes=MAX_BYTES)
    name = adapter_cls.name + FIXTURES_SUFFIX
    if fixtures_dir is None or not (Path(fixtures_dir) / name).is_dir():
        return None
    return FixtureTransport(Path(fixtures_dir), name, rate=rate)


def _due(session, source, now, limit):
    """Return `(id, external_id, url)` of the routes to read, new ones first."""
    rows = session.execute(
        text(
            f"""
            SELECT r.id, r.external_id, r.url,
                   (SELECT max(o.date) FROM {schema}.partner_outing_routes l
                    JOIN {schema}.partner_outings o ON o.id = l.outing_id
                    WHERE l.route_id = r.id) AS last_date
            FROM {schema}.partner_routes r
            WHERE r.source = :source AND r.url IS NOT NULL
              AND (r.details_status IS NULL
                   OR (r.details_status = 'failed'
                       AND r.details_attempts < :max_attempts
                       AND r.details_fetched_at < :now - make_interval(
                           hours => power(2, r.details_attempts - 1)::int)))
            ORDER BY (r.details_status IS NULL) DESC, last_date DESC NULLS LAST, r.id
            LIMIT :limit"""  # nosec B608 (constant SQL, values bound)
        ),
        {'source': source, 'now': now, 'max_attempts': MAX_ATTEMPTS, 'limit': limit},
    )
    return [(row.id, row.external_id, row.url) for row in rows]


def _mark(session, route_id, status, now, attempts=1):
    session.execute(
        text(
            f"""
            UPDATE {schema}.partner_routes
            SET details_status = :status, details_fetched_at = :now,
                details_attempts = details_attempts + :attempts
            WHERE id = :id"""  # nosec B608 (constant SQL, values bound)
        ),
        {'status': status, 'now': now, 'id': route_id, 'attempts': attempts},
    )


def _store(session, route_id, values, now):
    """Overwrite the route with what was read, never with a missing value."""
    session.execute(
        text(
            f"""
            UPDATE {schema}.partner_routes SET
                elevation_max = COALESCE(:elevation_max, elevation_max),
                summit_name = COALESCE(:summit_name, summit_name),
                geom_quality = CASE WHEN CAST(:lon AS float) IS NULL
                                    THEN geom_quality ELSE 'summit' END,
                geom = COALESCE(
                    ST_Transform(ST_SetSRID(ST_MakePoint(:lon, :lat), 4326), 3857),
                    geom)
            WHERE id = :id"""  # nosec B608 (constant SQL, values bound)
        ),
        {
            'id': route_id,
            'elevation_max': values.get('elevation_max'),
            'summit_name': values.get('summit_name'),
            'lon': values.get('lon'),
            'lat': values.get('lat'),
        },
    )
    _mark(session, route_id, 'ok', now, attempts=0)


def harvest_route_details(session, adapter_cls, transport, now):
    """Read the due route pages of a source; return `(counts, route ids read)`.

    Commits each page on its own. Never raises for a page; a block stops the
    phase. The caller refreshes the areas and matches of the routes read.
    """
    counts = {'ok': 0, 'failed': 0, 'invalid': 0}
    read = []
    source = adapter_cls.name
    due = _due(session, source, now, transport.rate.max_requests_per_run)
    for route_id, external_id, url in due:
        page = adapter_cls.route_details_url(external_id, url)
        if page is None:
            continue
        stop = False
        try:
            response = transport.get(page)
        except SourceBlocked as e:
            _mark(session, route_id, 'failed', now)
            counts['failed'] += 1
            log.warning('Partner route details %s: blocked, stopped: %s', source, e)
            stop = True
        except SourceDown as e:
            _mark(session, route_id, 'failed', now)
            counts['failed'] += 1
            stop = 'budget' in str(e)
        else:
            values = None
            if response.status == 200:
                values = adapter_cls.parse_route_details(response.text('utf-8'))
            if values:
                _store(session, route_id, values, now)
                counts['ok'] += 1
                read.append(route_id)
            else:
                _mark(session, route_id, 'invalid', now)
                counts['invalid'] += 1
        session.commit()
        if stop:
            break
    if due:
        log.info('Partner route details %s: %s', source, counts)
    return counts, read
