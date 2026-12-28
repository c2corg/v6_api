"""TEMPORARY: backfill the partner routes of the outings stored before the table.

Delete with the other `backfill_*` files once the routes are in
(c2corg/v6_api#2958).

`partner_routes` is written by the harvest and by the backfill of the outings, in
the transaction of their outings, with the facts the site gave for the route *at
that moment* (a skitour.fr topo, a gulliver.it itinerary read into the lookup
cache). The outings stored before the table existed name their routes (`routes`)
but have no row, and most of what the sites say of them (orientation, height
difference, grades, start, summits) was never attached to them.

A step of a source (skitour.fr and gulliver.it: the only ones that give facts;
bivouak.net and gipfelbuch.ch routes are written without by `make
fill-partner-routes`) has two phases, resumable through its cursor in
`guidebook.backfill_partner_states` (row `routes-<source>`):

1. `fetch`: read the route details the site still owes: the pages of
   `/api/topos` of skitour.fr (100 topos a request, from page 1 to the last), the
   route page of each gulliver.it route named by an outing and
   not cached yet, in ascending id order. They go to the lookup cache (`topo:<id>`,
   `route:<id>`), as the adapters keep them.
2. `store`: replay the stored outings of the source that name routes, a batch at
   a time (`partner_routes.replay_batch`), through the same `store_routes` as the
   harvest, with the facts read from that cache: the rows with their facts, the
   links to the waypoints of the places of the route, the links derived from the
   outings. Safe to run again, and while the harvest runs: the upsert merges.

Requests are bounded per step and spaced as the adapter asks (the backfill
transport). It never touches `partner_sources` or `harvest_sources`.
"""

import datetime
import logging

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from c2corg_api.jobs import partner_routes
from c2corg_api.jobs.backfill_partner_outings import (
    _locked_state,
    _option,
    backfill_transport,
)
from c2corg_api.jobs.harvest_partner_outings import (
    DbLookupCache,
    _clean_detail,
    _secrets,
    synthetic_allowed,
)
from c2corg_api.models import DBSession
from c2corg_api.models.backfill_partner_state import BackfillPartnerState
from c2corg_api.partners import normalise
from c2corg_api.partners.adapter import (
    ParseError,
    SourceBlocked,
    SourceDisabled,
    SourceDown,
    require_secrets,
)
from c2corg_api.partners.model import FetchContext
from c2corg_api.partners.sources import REGISTRY, gulliver, skitour
from c2corg_api.partners.transport import FixtureTransport

log = logging.getLogger(__name__)

# the sources that give the facts of a route
ROUTE_SOURCES = ('skitour', 'gulliver')
# detail requests a step: a page of topos is 100 of them (the skitour.fr API
# allows 1000 requests a day, shared with the harvest and the outings backfill),
# a gulliver.it route is one
DEFAULT_FETCHES = {'skitour': 10, 'gulliver': 30}
STORE_BATCH = 500
# a step gives up on a source after this many routes in a row that failed
MAX_FAILURES = 3
FETCHES_OPTION = ('partners.backfill.routes', 'PARTNERS_BACKFILL_ROUTES')


def state_key(name):
    return f'routes-{name}'


def fetches_per_step(settings, name):
    value = _option(settings, FETCHES_OPTION)
    return max(int(value), 0) if value else DEFAULT_FETCHES[name]


# -- what the sites owe -------------------------------------------------------

_GULLIVER_MISSING_SQL = text(
    """
    SELECT DISTINCT (r.value->>'id')::bigint AS route_id
    FROM guidebook.partner_outings p,
         jsonb_array_elements(
             CASE WHEN jsonb_typeof(p.routes) = 'array' THEN p.routes
                  ELSE '[]'::jsonb END) AS r(value)
    WHERE p.source = 'gulliver'
      AND r.value->>'id' ~ '^[0-9]{1,15}$'
      AND (r.value->>'id')::bigint > :after
      AND NOT EXISTS (
          SELECT 1 FROM guidebook.partner_lookups l
          WHERE l.source = 'gulliver' AND l.key = 'route:' || (r.value->>'id')
            AND (l.data->>'v' = :version OR l.data ? 'empty'))
    ORDER BY route_id
    LIMIT :limit"""
)


def _fetch_skitour(session, ctx, headers, fetches, cursor):
    """Read the next pages of the topos into the cache; return (cursor, 0)."""
    adapter = skitour.SkitourAdapter()
    page = int(cursor.get('page') or 1)
    for _ in range(fetches):
        items = adapter._items(
            ctx.transport.get(skitour.TOPOS_URL, params={'p': page}, headers=headers)
        )
        for item in items:
            slim = skitour.slim_topo(item)
            if slim is not None:
                ctx.lookups.put(f'topo:{slim["id"]}', slim)
        if len(items) < skitour.TOPOS_PAGE_SIZE:
            return {'phase': 'store', 'after': 0}, 0
        page += 1
    return {'phase': 'fetch', 'page': page}, 0


def _fetch_gulliver(session, ctx, fetches, cursor):
    """Read the routes still owed into the cache; return (cursor, routes skipped).

    A route with no usable answer is left behind (the cursor goes past it, the
    routes read are kept). Three in a row end the batch; when none was read at
    all the site is taken to be down: `SourceDown`, the cursor stays.
    """
    after = int(cursor.get('after') or 0)
    wanted = session.execute(
        _GULLIVER_MISSING_SQL,
        {'after': after, 'limit': fetches, 'version': str(gulliver.ROUTE_VERSION)},
    ).scalars()
    wanted = list(wanted)
    failures = skipped = read = 0
    for route_id in wanted:
        try:
            # WordPress redirects the id of a post to its page
            response = ctx.transport.get(f'{gulliver.SITE}/', params={'p': route_id})
            route = None
            if response.status == 200:
                route = gulliver.extract_route(response.text(), route_id)
            elif response.status == 404:  # the route was removed
                route = {'empty': True}
        except (SourceDown, ParseError, ValueError) as e:
            log.info('gulliver route %s not read: %s', route_id, e)
            route = None
        after = route_id
        if route is None:
            failures += 1
            skipped += 1
            if failures >= MAX_FAILURES:
                if not read:
                    raise SourceDown(f'{failures} gulliver routes in a row not read')
                return {'phase': 'fetch', 'after': after}, skipped
        else:
            failures = 0
            read += 1
            ctx.lookups.put(f'route:{route_id}', route)
    if len(wanted) < fetches:
        return {'phase': 'store', 'after': 0}, skipped
    return {'phase': 'fetch', 'after': after}, skipped


def facts_reader(name, lookups):
    """Return `route_facts(outing row, route id)` for `replay_batch`, from the cache.

    As the gulliver.it harvest does, the ski rating of an outing is the one of its
    route's facts (the route's own grade is a Blachere one).
    """
    memo = {}

    def read(outing, route_id):
        if outing.source != name or not route_id.isdigit():
            return None
        if route_id not in memo:
            if name == 'skitour':
                memo[route_id] = skitour.topo_facts(lookups.get(f'topo:{route_id}'))
            else:
                cached = lookups.get(f'route:{route_id}')
                usable = cached and cached.get('v') == gulliver.ROUTE_VERSION
                memo[route_id] = gulliver.route_facts(cached) if usable else None
        facts = memo[route_id]
        if facts and name == 'gulliver' and outing.ski_rating_min:
            facts = {
                **facts,
                'ski_rating_min': outing.ski_rating_min,
                'ski_rating': outing.ski_rating_max,
            }
        # as the adapters' `normalise.route` does: no null that would replace a
        # stored figure, coordinates checked
        return normalise.route_facts(facts) if facts else None

    return read


def _store(session, name, now, lookups, batch, cursor):
    """Replay a batch of outings; return the cursor (`done` at the end)."""
    after = int(cursor.get('after') or 0)
    last, ids = partner_routes.replay_batch(
        session,
        now,
        after,
        batch,
        source=name,
        lookups=lookups,
        route_facts=facts_reader(name, lookups),
    )
    if last is None:
        return {'done': True}, 0
    return {'phase': 'store', 'after': last}, len(ids)


# -- a step -------------------------------------------------------------------


def backfill_routes_source(
    session, name, settings, now, fetches=None, batch=None, transport=None
):
    """Run one step of the routes of a source; return its summary. Commits.

    The summary has the keys of `backfill_source`; `upserted` counts the routes
    written.
    """
    key = state_key(name)
    summary = {'source': key, 'fetched': 0, 'upserted': 0, 'requests': 0}
    state = _locked_state(session, key)
    if state is None:
        session.rollback()
        return {**summary, 'status': 'busy', 'detail': 'another step runs'}
    cursor = dict(state.cursor or {})
    if cursor.get('done'):
        session.commit()
        return {**summary, 'status': 'done', 'cursor': cursor}

    fetches = fetches_per_step(settings, name) if fetches is None else fetches
    batch = batch or STORE_BATCH
    adapter_cls = REGISTRY[name]
    if transport is None:
        # `/?p=<id>` of gulliver redirects to the page of the route: two
        # requests, both spaced and counted
        redirects = name == 'gulliver'
        transport = backfill_transport(
            name,
            settings,
            2 * fetches if redirects else fetches,
            same_host_redirects=redirects,
        )
    fixtures = isinstance(transport, FixtureTransport)
    secrets = _secrets(adapter_cls, fixtures)
    lookups = DbLookupCache(session, name)
    status, detail, new_cursor, skipped = 'ok', None, None, 0
    try:
        if fixtures and transport.synthetic and not synthetic_allowed(settings):
            raise SourceDisabled(
                'synthetic fixtures and partners.allow_synthetic is not true'
            )
        phase = cursor.get('phase') or ('fetch' if fetches else 'store')
        if phase == 'fetch' and fetches:
            ctx = FetchContext(
                since=datetime.date.min,
                now=now,
                cursor=None,
                transport=transport,
                lookups=lookups,
                secrets=secrets,
            )
            if name == 'skitour':
                require_secrets(ctx, skitour.SkitourAdapter.required_secrets)
                headers = {'cle': secrets['SKITOUR_API_KEY']}
                new_cursor, skipped = _fetch_skitour(
                    session, ctx, headers, fetches, cursor
                )
            else:
                new_cursor, skipped = _fetch_gulliver(session, ctx, fetches, cursor)
        else:
            # a cursor of the fetch phase counts route ids, not outing ids
            replay = cursor if cursor.get('phase') == 'store' else {}
            new_cursor, summary['upserted'] = _store(
                session, name, now, lookups, batch, replay
            )
        if skipped:
            status = 'degraded'
            detail = f'{skipped} routes without a usable answer, skipped'
    except SourceDisabled as e:
        status, detail = 'disabled', str(e)
    except SourceBlocked as e:
        status, detail = 'blocked', str(e)
    except SourceDown as e:
        status, detail = 'down', str(e)
    except ParseError as e:
        status, detail = 'failing', str(e)
    except Exception as e:
        log.warning('Backfill of the routes of %s failed', name, exc_info=True)
        status, detail = 'failing', f'{type(e).__name__}: {e}'

    if status in ('ok', 'degraded'):
        state.cursor = new_cursor
        if new_cursor.get('done'):
            state.finished_at = now
    else:
        session.rollback()
        state = session.scalars(
            select(BackfillPartnerState)
            .where(BackfillPartnerState.source == key)
            .with_for_update()
        ).one()
    summary['requests'] = transport.request_count
    state.floor = None
    state.steps = (state.steps or 0) + 1
    state.requests = (state.requests or 0) + summary['requests']
    state.upserted = (state.upserted or 0) + summary['upserted']
    state.last_run_at = now
    state.last_status = status
    masked = {} if fixtures else secrets
    state.last_detail = _clean_detail(detail, masked) if detail else None
    session.commit()
    summary.update(status=status, detail=state.last_detail, cursor=state.cursor)
    log.info(
        'Backfill of the routes of %s: %s, %d routes, %d requests, cursor %s',
        name,
        status,
        summary['upserted'],
        summary['requests'],
        state.cursor,
    )
    return summary


def backfill_routes(settings, name, now=None, fetches=None, steps=1, progress=None):
    """Run up to `steps` steps of the routes of a source; return the summaries.

    Stops early when the source is done, busy, or a step failed. Never raises.
    """
    progress = progress or (lambda line: None)
    summaries = []
    if name not in ROUTE_SOURCES:
        return summaries
    try:
        for _ in range(steps):
            moment = now or datetime.datetime.now(datetime.UTC)
            with Session(
                DBSession.get_bind(), join_transaction_mode='create_savepoint'
            ) as session:
                summary = backfill_routes_source(
                    session, name, settings, moment, fetches=fetches
                )
            summaries.append(summary)
            progress(
                f'{summary["source"]}: {summary["status"]}, '
                f'{summary["upserted"]} routes, {summary["requests"]} requests, '
                f'cursor {summary.get("cursor")} {summary.get("detail") or ""}'.rstrip()
            )
            if summary['status'] not in ('ok', 'degraded') or (
                summary.get('cursor') or {}
            ).get('done'):
                break
    except Exception as e:
        log.exception('Backfill of the routes of %s failed', name)
        summaries.append(
            {
                'source': state_key(name),
                'status': 'failing',
                'detail': f'{type(e).__name__}: {e}',
                'fetched': 0,
                'upserted': 0,
                'requests': 0,
            }
        )
    return summaries


def reset_routes(session, names):
    """Forget where the routes of these sources are: the next step starts over."""
    for name in names:
        row = session.get(BackfillPartnerState, state_key(name))
        if row is not None:
            session.delete(row)
    session.commit()


def routes_report(session):
    """Return, by source: the routes the outings name, stored, and with facts."""
    named = dict(
        session.execute(
            text(
                """
                SELECT p.source, count(DISTINCT r.value->>'id')
                FROM guidebook.partner_outings p,
                     jsonb_array_elements(
                         CASE WHEN jsonb_typeof(p.routes) = 'array'
                              THEN p.routes ELSE '[]'::jsonb END) AS r(value)
                GROUP BY p.source"""
            )
        ).all()
    )
    stored = {
        row.source: row
        for row in session.execute(
            text(
                """
                SELECT source, count(*) AS stored,
                       count(*) FILTER (WHERE facts IS NOT NULL) AS with_facts
                FROM guidebook.partner_routes GROUP BY source"""
            )
        )
    }
    states = {
        row.source: row
        for row in session.scalars(
            select(BackfillPartnerState).where(
                BackfillPartnerState.source.like('routes-%')
            )
        )
    }
    report = {}
    for name in ROUTE_SOURCES:
        walk, row = states.get(state_key(name)), stored.get(name)
        report[name] = {
            'named': named.get(name, 0),
            'stored': row.stored if row else 0,
            'with_facts': row.with_facts if row else 0,
            'status': walk.last_status if walk else None,
            'done': bool(walk and walk.cursor and walk.cursor.get('done')),
            'cursor': walk.cursor if walk else None,
            'steps': walk.steps if walk else 0,
            'requests': walk.requests if walk else 0,
            'last_run_at': walk.last_run_at.isoformat()
            if walk and walk.last_run_at
            else None,
            'detail': walk.last_detail if walk else None,
        }
    return report
