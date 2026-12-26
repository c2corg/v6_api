"""TEMPORARY: backfill the older outings of the partner sites (c2corg/v6_api#2763).

Delete with the other `backfill_*` files once the history is imported.

The harvest (`harvest_partner_outings`) reads the latest reports of each site.
This job walks the older ones, a step at a time: a step reads a few pages of a
source (`partners/backfill_sources.py`), stores their outings exactly as the
harvest does (`_store`: locations, upsert by source and external id, areas;
the lookups in the same cache), and saves where it stopped in
`guidebook.backfill_partner_states`, committed with the outings. A step that
fails stores nothing and keeps the cursor: the next step tries again.

The floor is the oldest date imported (`PARTNERS_BACKFILL_FLOOR`, else
`default_floor` of the source). When it is lower than the one of the last step,
a walk of skitour.fr or gulliver.it, done or not, goes on to it.

It never touches the state of the harvest: no `partner_sources` (the health of
`/partner-outings/sources`), no `harvest_sources` (schedule, back-off, `/health`).

Run it by hand (`make backfill-partners`, `scripts/jobs/backfill_partners.py`)
or let the scheduler run a step of each source every hour: set
`PARTNERS_BACKFILL_SOURCES` (`all`, or `skitour,bivouak`...) in the environment
of the scheduler. The sources switched off for the harvest are never
backfilled (unless `--force` by hand).
"""

import datetime
import logging
import os
import time
from collections import Counter
from pathlib import Path

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from c2corg_api.jobs.harvest_partner_outings import (
    DEFAULT_FIXTURES_DIR as HARVEST_FIXTURES_DIR,
)
from c2corg_api.jobs.harvest_partner_outings import (
    MAX_ITEM_ERROR_RATIO,
    MIN_ITEM_ERRORS,
    DbLookupCache,
    _clean_detail,
    _fixture_shift,
    _secrets,
    _store,
    enabled_sources,
    synthetic_allowed,
)
from c2corg_api.jobs.partner_tracks import (
    TIMEOUT_S,
    harvest_tracks,
    has_tracks,
    track_transport,
)
from c2corg_api.models import DBSession
from c2corg_api.models.backfill_partner_state import BackfillPartnerState
from c2corg_api.models.partner_outing import PartnerOuting
from c2corg_api.partners import gpx
from c2corg_api.partners.adapter import (
    ParseError,
    SourceBlocked,
    SourceDisabled,
    SourceDown,
)
from c2corg_api.partners.backfill_sources import BACKFILLERS, season_of
from c2corg_api.partners.backfill_transport import (
    BackfillFixtureTransport,
    BackfillHttpTransport,
)
from c2corg_api.partners.model import FetchContext, RateLimit
from c2corg_api.partners.sources import REGISTRY
from c2corg_api.partners.transport import FixtureTransport, HttpTransport

log = logging.getLogger(__name__)

# the default floor: the start of the season 5 seasons ago (2022-09-01 in
# November 2026), 8 for the sources of `SOURCE_SEASONS` (2019-09-01)
DEFAULT_SEASONS = 5
# skitour.fr and gulliver.it: 3 seasons more. A walk made with a higher floor
# goes on to it (`rewind` of their backfiller)
SOURCE_SEASONS = {'skitour': 8, 'gulliver': 8}
DEFAULT_EVERY_MINUTES = 30
# no new source is started in a run lasting more than this: a run over the
# interval makes the scheduler skip the next one, and the sources behind the slow
# one would wait for ever; the next run starts with the one waiting the longest
RUN_BUDGET_S = 25 * 60
# the GPX files read after the steps of a source (skitour.fr, gulliver.it):
# per run, and the seconds between two of them. They are public static files
# (no API key, no quota): 5 s apart.
DEFAULT_TRACKS = 50
DEFAULT_TRACKS_INTERVAL_S = 5.0
DEFAULT_FIXTURES_DIR = (
    Path(__file__).resolve().parent.parent / 'tests' / 'partners' / 'backfill_fixtures'
)
# settings key, else environment variable
SOURCES_OPTION = ('partners.backfill.sources', 'PARTNERS_BACKFILL_SOURCES')
FLOOR_OPTION = ('partners.backfill.floor', 'PARTNERS_BACKFILL_FLOOR')
EVERY_OPTION = ('partners.backfill.every_minutes', 'PARTNERS_BACKFILL_EVERY_MINUTES')
TRACKS_OPTION = ('partners.backfill.tracks', 'PARTNERS_BACKFILL_TRACKS')
TRACKS_INTERVAL_OPTION = (
    'partners.backfill.tracks_interval_seconds',
    'PARTNERS_BACKFILL_TRACKS_INTERVAL_SECONDS',
)


def _option(settings, option):
    key, env = option
    value = settings.get(key)
    if value is None or str(value).strip() == '':
        value = os.getenv(env, '')
    return str(value).strip()


def default_floor(today, source=None):
    """Return the start of the season some seasons ago, as many as `source` has."""
    seasons = SOURCE_SEASONS.get(source, DEFAULT_SEASONS)
    return datetime.date(season_of(today) - seasons, 9, 1)


def configured_floor(settings, today, source=None):
    """Return the floor of `source`: the one set for all, else its default."""
    value = _option(settings, FLOOR_OPTION)
    if value:
        return datetime.date.fromisoformat(value)
    return default_floor(today, source)


def backfill_sources(settings, requested=None, force=False):
    """Return the sources to backfill: asked (or configured), and switched on.

    `requested`: names, or `['all']`; None reads `PARTNERS_BACKFILL_SOURCES`.
    The sources switched off for the harvest are left out, unless `force`.
    """
    if requested is None:
        requested = [s for s in _option(settings, SOURCES_OPTION).split(',') if s]
    requested = [s.strip() for s in requested if s.strip()]
    if 'all' in requested:
        requested = list(BACKFILLERS)
    unknown = sorted(set(requested) - set(BACKFILLERS))
    if unknown:
        raise ValueError(f'unknown partner sources: {", ".join(unknown)}')
    allowed = set(BACKFILLERS) if force else set(enabled_sources(settings))
    return [name for name in BACKFILLERS if name in requested and name in allowed]


def backfill_transport(name, settings, requests, same_host_redirects=False):
    """Return the transport of a step: the site, or the backfill fixtures."""
    adapter_cls = REGISTRY[name]
    rate = RateLimit(
        adapter_cls.rate.min_interval_s, requests, adapter_cls.rate.timeout_s
    )
    kind = str(settings.get('partners.transport') or 'http').strip().lower()
    if kind == 'http':
        return BackfillHttpTransport(rate, same_host_redirects=same_host_redirects)
    if kind == 'fixtures':
        directory = settings.get('partners.backfill.fixtures_dir') or (
            DEFAULT_FIXTURES_DIR
        )
        return BackfillFixtureTransport(Path(directory), name, rate=rate)
    raise ValueError(f'Unknown partners.transport: {kind}')


def _locked_state(session, name):
    """Return the state row of a source, locked; None when another step holds it."""
    session.execute(
        insert(BackfillPartnerState).values(source=name).on_conflict_do_nothing()
    )
    # committed apart: a step that fails rolls back to a row that exists
    session.commit()
    return session.scalars(
        select(BackfillPartnerState)
        .where(BackfillPartnerState.source == name)
        .with_for_update(skip_locked=True)
    ).one_or_none()


def backfill_source(
    session, name, settings, now, floor, pages=None, details=None, transport=None
):
    """Run one step of the backfill of a source; return its summary. Commits.

    The summary: `status` (`ok`, `degraded`, `done` when there was nothing
    left, `busy` when another step holds the source, or the failure:
    `disabled`, `blocked`, `down`, `failing`), `detail`, `fetched`,
    `upserted`, `requests`, `cursor`.
    """
    backfiller = BACKFILLERS[name]()
    adapter_cls = REGISTRY[name]
    pages = pages or backfiller.pages_per_run
    details = backfiller.details_per_run if details is None else details
    summary = {'source': name, 'fetched': 0, 'upserted': 0, 'requests': 0}

    log.info('Backfill of %s: step starts', name)
    state = _locked_state(session, name)
    if state is None:
        session.rollback()
        return {**summary, 'status': 'busy', 'detail': 'another step runs'}
    cursor, rewound = state.cursor, False
    rewind = getattr(backfiller, 'rewind', None)
    # the floor went down since the last step: what it dropped is to be read
    if rewind and cursor and state.floor and floor < state.floor:
        cursor, rewound = rewind(cursor, state.floor), True
        log.info(
            'Backfill of %s: floor %s, was %s, cursor %s',
            name,
            floor,
            state.floor,
            cursor,
        )
    if cursor and cursor.get('done'):
        session.commit()
        return {**summary, 'status': 'done', 'cursor': cursor}

    if transport is None:
        # the addresses of gulliver are read from its pages: a redirect must
        # not lead to another site
        transport = backfill_transport(
            name,
            settings,
            backfiller.requests(pages, details),
            same_host_redirects=name == 'gulliver',
        )
    fixtures = isinstance(transport, FixtureTransport)
    secrets = _secrets(adapter_cls, fixtures)
    shift = _fixture_shift(name, transport, now)
    lookups = DbLookupCache(session, name)
    status, detail, result = 'ok', None, None
    try:
        if fixtures and transport.synthetic and not synthetic_allowed(settings):
            raise SourceDisabled(
                'synthetic fixtures and partners.allow_synthetic is not true'
            )

        def stored(external_ids):
            query = select(PartnerOuting.external_id).where(
                PartnerOuting.source == name,
                PartnerOuting.external_id.in_(external_ids),
            )
            return set(session.scalars(query))

        ctx = FetchContext(
            since=floor - shift,
            now=now - shift,
            cursor=cursor,
            transport=transport,
            lookups=lookups,
            secrets=secrets,
            stored=stored,
        )
        result = backfiller.step(ctx, pages, details)
    except SourceDisabled as e:
        status, detail = 'disabled', str(e)
    except SourceBlocked as e:
        status, detail = 'blocked', str(e)
    except SourceDown as e:
        status, detail = 'down', str(e)
    except ParseError as e:
        status, detail = 'failing', str(e)
    except Exception as e:
        log.warning('Backfill of %s failed', name, exc_info=True)
        status, detail = 'failing', f'{type(e).__name__}: {e}'

    skipped = Counter()
    if result is not None:
        skipped = Counter(result.skipped)
        seen = len(result.outings) + result.item_errors
        if result.item_errors > max(MIN_ITEM_ERRORS, MAX_ITEM_ERROR_RATIO * seen):
            status = 'failing'
            detail = f'{result.item_errors} items failed to parse out of {seen}'
        else:
            if result.item_errors or skipped['lookup_failed']:
                status = 'degraded'
                detail = (
                    f'{result.item_errors} items failed to parse, '
                    f'{skipped["lookup_failed"]} lookups failed'
                )
            try:
                summary['upserted'] = _store(
                    session, result, shift, now, settings, skipped, lookups
                )
                summary['fetched'] = len(result.outings)
            except Exception as e:
                log.warning('Backfill of %s: storing failed', name, exc_info=True)
                status, detail = 'failing', f'{type(e).__name__}: {e}'

    if status in ('ok', 'degraded'):
        state.cursor = result.cursor
        if result.cursor and result.cursor.get('done'):
            state.finished_at = now
        elif rewound:
            state.finished_at = None
    else:
        # nothing of the step is kept, but its outcome; the cursor stays
        session.rollback()
        state = session.scalars(
            select(BackfillPartnerState)
            .where(BackfillPartnerState.source == name)
            .with_for_update()
        ).one()
        if rewound:
            # the floor is recorded below: the rewound cursor goes with it
            state.cursor, state.finished_at = cursor, None
    summary['requests'] = transport.request_count
    state.floor = floor
    state.steps = (state.steps or 0) + 1
    state.requests = (state.requests or 0) + summary['requests']
    state.fetched = (state.fetched or 0) + summary['fetched']
    state.upserted = (state.upserted or 0) + summary['upserted']
    state.last_run_at = now
    state.last_status = status
    masked = {} if fixtures else secrets
    state.last_detail = _clean_detail(detail, masked) if detail else None
    session.commit()
    summary.update(
        status=status,
        detail=state.last_detail,
        cursor=state.cursor,
        skipped=dict(skipped),
    )
    log.info(
        'Backfill of %s: %s, %d upserted, %d requests, cursor %s',
        name,
        status,
        summary['upserted'],
        summary['requests'],
        state.cursor,
    )
    return summary


def reset_sources(session, names):
    """Forget where the backfill of these sources is: the next step starts over."""
    for name in names:
        row = session.get(BackfillPartnerState, name)
        if row is not None:
            session.delete(row)
    session.commit()


def states(session):
    """Return the state rows, by source."""
    return {
        row.source: row
        for row in session.scalars(
            select(BackfillPartnerState).order_by(BackfillPartnerState.source)
        )
    }


def tracks_per_step(settings):
    value = _option(settings, TRACKS_OPTION)
    return max(int(value), 0) if value else DEFAULT_TRACKS


def backfill_tracks(settings, name, now=None, per_run=None):
    """Read the GPX files of the outings of a source that have no track yet.

    The harvest reads 3 files per run, enough for the new outings, not for the
    thousands of the backfill: this reads `per_run` more (newest outings first,
    the harvest's own phase and rules: `harvest_tracks`), after the steps of the
    source, whether or not its walk is done. Each file is committed on its own.
    Returns the counts (`ok`, `failed`, `invalid`), None when the source has no
    tracks or the phase is off. Never raises.
    """
    adapter_cls = REGISTRY[name]
    per_run = tracks_per_step(settings) if per_run is None else per_run
    if per_run <= 0 or not has_tracks(adapter_cls):
        return None
    now = now or datetime.datetime.now(datetime.UTC)
    try:
        interval = float(
            _option(settings, TRACKS_INTERVAL_OPTION) or DEFAULT_TRACKS_INTERVAL_S
        )
        kind = str(settings.get('partners.transport') or 'http').strip().lower()
        if kind == 'http':
            transport = HttpTransport(
                RateLimit(interval, per_run, TIMEOUT_S),
                max_bytes=gpx.MAX_BYTES,
                same_host_redirects=True,
            )
        else:
            directory = settings.get('partners.fixtures_dir') or HARVEST_FIXTURES_DIR
            transport = track_transport(
                adapter_cls,
                {**settings, 'partners.tracks_per_run': per_run},
                directory,
            )
        if transport is None:
            return None
        log.info('Backfill of the tracks of %s: up to %d files', name, per_run)
        with Session(
            DBSession.get_bind(), join_transaction_mode='create_savepoint'
        ) as session:
            counts = harvest_tracks(session, adapter_cls, transport, now, settings)
            state = session.get(BackfillPartnerState, name)
            if state is not None and counts['ok']:
                state.tracks = (state.tracks or 0) + counts['ok']
                session.commit()
        log.info('Backfill of the tracks of %s: %s', name, counts)
        return counts
    except Exception:
        log.exception('Backfill of the tracks of %s failed', name)
        return None


def report(session):
    """Return where the backfill is, by source: the state row and what it stored.

    Per source: the walk (`status`, `cursor`, `floor`, `steps`...), then counts
    over the stored outings: `outings`, `with_routes` (read) / `routes_unread`
    (NULL: no detail page read yet), `with_waypoints` (linked to a c2c
    waypoint), `with_gpx` (links a GPX file), `tracks` (points stored) and
    `tracks_pending` (a file still to read).
    """
    rows = states(session)
    counts = {
        row.source: row
        for row in session.execute(
            text(
                """
                SELECT p.source,
                    count(*) AS outings,
                    count(*) FILTER (WHERE jsonb_array_length(p.routes) > 0)
                        AS with_routes,
                    count(*) FILTER (WHERE p.routes IS NULL) AS routes_unread,
                    count(*) FILTER (WHERE EXISTS (
                        SELECT 1 FROM guidebook.partner_outing_waypoints w
                        WHERE w.outing_id = p.id)) AS with_waypoints,
                    count(*) FILTER (WHERE p.gpx_url IS NOT NULL) AS with_gpx,
                    count(*) FILTER (WHERE t.status = 'ok'
                        AND t.geom IS NOT NULL) AS tracks,
                    count(*) FILTER (WHERE p.gpx_url IS NOT NULL
                        AND (t.id IS NULL OR t.gpx_url <> p.gpx_url
                             OR t.status = 'failed')) AS tracks_pending,
                    min(p.date) AS oldest, max(p.date) AS newest
                FROM guidebook.partner_outings p
                LEFT JOIN guidebook.partner_tracks t
                    ON t.source = p.source AND t.external_id = p.external_id
                GROUP BY p.source"""
            )
        )
    }
    from c2corg_api.jobs.backfill_partner_routes import routes_report

    routes = routes_report(session)
    report = {}
    for name in BACKFILLERS:
        row, count = rows.get(name), counts.get(name)
        entry = {
            'status': row.last_status if row else None,
            'done': bool(row and row.cursor and row.cursor.get('done')),
            'cursor': row.cursor if row else None,
            'floor': row.floor.isoformat() if row and row.floor else None,
            'steps': row.steps if row else 0,
            'requests': row.requests if row else 0,
            'upserted': row.upserted if row else 0,
            'tracks_read': row.tracks if row else 0,
            'last_run_at': row.last_run_at.isoformat()
            if row and row.last_run_at
            else None,
            'finished_at': row.finished_at.isoformat()
            if row and row.finished_at
            else None,
            'detail': row.last_detail if row else None,
        }
        if count is not None:
            entry.update(
                outings=count.outings,
                oldest=count.oldest.isoformat(),
                newest=count.newest.isoformat(),
                with_routes=count.with_routes,
                routes_unread=count.routes_unread,
                with_waypoints=count.with_waypoints,
                with_gpx=count.with_gpx,
                tracks=count.tracks,
                tracks_pending=count.tracks_pending,
            )
        if name in routes:
            entry['routes'] = routes[name]
        report[name] = entry
    return report


def describe(summary):
    """Return a line telling what a step did (the summary of `backfill_source`)."""
    return (
        f'{summary["source"]}: {summary["status"]}, '
        f'{summary["upserted"]} upserted, {summary["requests"]} requests, '
        f'cursor {summary.get("cursor")} {summary.get("detail") or ""}'
    ).rstrip()


def backfill_partner_outings(
    settings,
    sources,
    floor=None,
    steps=1,
    pages=None,
    details=None,
    now=None,
    tracks=None,
    progress=None,
    budget_s=None,
    routes=None,
):
    """Run up to `steps` steps of each source; return the summaries.

    A source stops early when it is done, busy, or a step failed. Then the GPX
    files of its outings are read (`backfill_tracks`, `tracks` files at most,
    the default when None, 0: none), also once its walk is done: the summary
    of the last step gets them as `tracks`. The routes of skitour.fr and gulliver.it
    follow (`backfill_partner_routes`, `routes` detail requests at most, the
    default when None, 0: only the replay of the outings). `progress`, when given,
    is called with a line of text as each step and track phase ends. No source is
    started once `budget_s` seconds (None: no limit) have passed since the call.
    """
    progress = progress or (lambda line: None)
    started = time.monotonic()
    summaries = []
    for name in sources:
        if budget_s is not None and time.monotonic() - started > budget_s:
            progress(f'{name}: not started, out of time')
            log.info('Backfill: out of time, %s and the next ones wait', name)
            break
        for _ in range(steps):
            moment = now or datetime.datetime.now(datetime.UTC)
            progress(f'{name}: step starts')
            with Session(
                DBSession.get_bind(), join_transaction_mode='create_savepoint'
            ) as session:
                summary = backfill_source(
                    session,
                    name,
                    settings,
                    moment,
                    floor or configured_floor(settings, moment.date(), name),
                    pages=pages,
                    details=details,
                )
            summaries.append(summary)
            progress(describe(summary))
            if summary['status'] not in ('ok', 'degraded') or (
                summary.get('cursor') or {}
            ).get('done'):
                break
        if summaries and summaries[-1]['source'] == name:
            if summaries[-1]['status'] != 'busy':
                counts = backfill_tracks(settings, name, now, tracks)
                if counts is not None:
                    summaries[-1]['tracks'] = counts
                    progress(f'{name}: tracks {counts}')
        # the route details of the sources that give them (a module of its own,
        # which imports this one)
        if name in ('skitour', 'gulliver'):
            from c2corg_api.jobs.backfill_partner_routes import backfill_routes

            summaries.extend(
                backfill_routes(settings, name, now, routes, steps, progress)
            )
    return summaries


def _longest_waiting_first(sources):
    """Return the sources, the one whose last step is the oldest first."""
    never = datetime.datetime.min.replace(tzinfo=datetime.UTC)
    with Session(DBSession.get_bind()) as session:
        rows = states(session)
    return sorted(
        sources,
        key=lambda name: (rows[name].last_run_at if name in rows else None) or never,
    )


def backfill_partner_outings_job(settings):
    """Scheduler entry point: one step of each configured source. Never raises.

    The run stops starting sources after `RUN_BUDGET_S`; as the next run begins
    with the sources waiting the longest, none is left behind by a slow one.
    """
    try:
        sources = _longest_waiting_first(backfill_sources(settings))
        backfill_partner_outings(settings, sources, budget_s=RUN_BUDGET_S)
    except Exception:
        log.exception('Backfill of the partner outings failed')


def register_backfill_job(scheduler, settings):
    """Add the backfill to the scheduler when `PARTNERS_BACKFILL_SOURCES` is set."""
    try:
        sources = backfill_sources(settings)
    except ValueError:
        log.exception('PARTNERS_BACKFILL_SOURCES is wrong: no backfill')
        return
    if not sources:
        return
    every = int(_option(settings, EVERY_OPTION) or DEFAULT_EVERY_MINUTES)
    scheduler.add_job(
        backfill_partner_outings_job,
        id='backfill_partner_outings',
        name='Backfill the older partner outings (temporary)',
        trigger='interval',
        minutes=every,
        max_instances=1,
        coalesce=True,
        kwargs={'settings': settings},
    )
    log.info('Backfill of the partner outings every %d min: %s', every, sources)
