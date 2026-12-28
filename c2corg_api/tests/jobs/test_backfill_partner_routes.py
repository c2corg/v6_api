"""TEMPORARY: the backfill of the partner routes (jobs.backfill_partner_routes).

Delete with the other `backfill_*` files (c2corg/v6_api#2958).
"""

import dataclasses
import datetime
from collections import Counter
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from c2corg_api.jobs import backfill_partner_outings as outings_backfill
from c2corg_api.jobs import backfill_partner_routes as backfill
from c2corg_api.jobs import harvest_partner_outings as job
from c2corg_api.models.backfill_partner_state import BackfillPartnerState
from c2corg_api.models.partner_outing import PartnerLookup, PartnerRoute
from c2corg_api.partners.adapter import SourceBlocked
from c2corg_api.partners.lookups import MemoryLookupCache
from c2corg_api.partners.model import FetchResult, HarvestedRoute
from c2corg_api.tests.jobs.test_harvest_partner_outings import NOW, SETTINGS, outing

GULLIVER_ROUTES = (
    Path(__file__).resolve().parent.parent
    / 'partners'
    / 'fixtures'
    / 'gulliver'
    / 'cialma_la_o_punta_cia_da_carello.html'
)
SKITOUR_SETTINGS = {**SETTINGS, 'partners.transport': 'http'}


@pytest.fixture
def db(db_connection):
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


class Answer:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    def json(self):
        return self.payload

    def text(self):
        return self.payload


class Site:
    """A transport that answers from a function of (url, params)."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    @property
    def request_count(self):
        return len(self.calls)

    def get(self, url, params=None, headers=None):
        self.calls.append((url, params))
        return self.answer(url, params)


def store(db, source, *outings):
    """Store outings that name routes without facts, as before the table."""
    outings = [dataclasses.replace(o, source=source) for o in outings]
    job._store(
        db,
        FetchResult(outings=outings),
        datetime.timedelta(0),
        NOW,
        SETTINGS,
        Counter(),
        MemoryLookupCache(),
    )
    # the routes of the outings of before the table: none
    db.execute(PartnerRoute.__table__.delete())
    db.commit()


def route_row(db, source, external_id):
    db.expire_all()
    return db.scalars(
        select(PartnerRoute).where(
            PartnerRoute.source == source, PartnerRoute.external_id == external_id
        )
    ).one_or_none()


def put(db, source, key, data):
    job.DbLookupCache(db, source).put(key, data)
    db.commit()


def step(db, name, site, **kwargs):
    return backfill.backfill_routes_source(
        db, name, SETTINGS, NOW, transport=site, **kwargs
    )


def cursor(db, name):
    db.expire_all()
    return db.get(BackfillPartnerState, backfill.state_key(name)).cursor


def test_the_stored_outings_give_their_routes_the_facts_of_the_cache(db):
    store(db, 'skitour', outing('1', routes=(HarvestedRoute('10', 'Topo'),)))
    assert route_row(db, 'skitour', '10') is None
    put(
        db,
        'skitour',
        'topo:10',
        {'id': 10, 'denivele': 1200, 'orientation': 'N', 'start': {}},
    )
    site = Site(lambda url, params: pytest.fail('no request is made'))

    summary = step(db, 'skitour', site, fetches=0)

    assert summary['status'] == 'ok'
    assert summary['upserted'] == 1
    assert summary['requests'] == 0
    row = route_row(db, 'skitour', '10')
    assert row.facts['height_diff_up'] == 1200
    assert cursor(db, 'skitour')['phase'] == 'store'
    # the next step finds nothing more to replay: done, and it stays done
    assert step(db, 'skitour', site, fetches=0)['cursor'] == {'done': True}
    assert step(db, 'skitour', site, fetches=0)['status'] == 'done'


def test_gulliver_reads_the_routes_it_lacks_then_stores_them(db):
    store(db, 'gulliver', outing('1', routes=(HarvestedRoute('10191', 'Cialma'),)))
    page = GULLIVER_ROUTES.read_text()
    site = Site(lambda url, params: Answer(page))

    first = step(db, 'gulliver', site, fetches=10)

    assert first['requests'] == 1
    assert site.calls[0] == ('https://www.gulliver.it/', {'p': 10191})
    assert db.get(PartnerLookup, ('gulliver', 'route:10191')) is not None
    assert cursor(db, 'gulliver') == {'phase': 'store', 'after': 0}
    assert step(db, 'gulliver', site, fetches=10)['upserted'] == 1
    row = route_row(db, 'gulliver', '10191')
    assert row.facts['height_diff_up'] == 795
    assert row.facts['elevation_max'] == 2196
    # cached routes are not asked again
    assert len(site.calls) == 1


def test_a_route_without_answer_is_left_behind_not_asked_for_ever(db):
    store(
        db,
        'gulliver',
        outing('1', routes=(HarvestedRoute('1', 'A'),)),
        outing('2', routes=(HarvestedRoute('2', 'B'),)),
    )
    site = Site(lambda url, params: Answer({}, status=500))

    step(db, 'gulliver', site, fetches=1)

    # route 1 failed once: the cursor went past it
    assert cursor(db, 'gulliver') == {'phase': 'fetch', 'after': 1}


def test_a_blocked_site_keeps_the_cursor_and_stores_nothing(db):
    store(db, 'gulliver', outing('1', routes=(HarvestedRoute('1', 'A'),)))

    def blocked(url, params):
        raise SourceBlocked('Cloudflare')

    summary = step(db, 'gulliver', Site(blocked), fetches=5)

    assert summary['status'] == 'blocked'
    state = db.get(BackfillPartnerState, backfill.state_key('gulliver'))
    assert state.cursor is None
    assert state.last_status == 'blocked'
    assert route_row(db, 'gulliver', '1') is None


def test_the_sources_without_facts_are_not_in_the_routes_backfill(db):
    assert backfill.backfill_routes(SETTINGS, 'bivouak') == []


def test_the_report_counts_the_routes_named_stored_and_with_facts(db):
    store(db, 'skitour', outing('1', routes=(HarvestedRoute('10', 'Topo'),)))
    put(db, 'skitour', 'topo:10', {'id': 10, 'denivele': 900, 'start': {}})
    step(db, 'skitour', Site(lambda *a: None), fetches=0)

    report = backfill.routes_report(db)

    assert report['skitour']['named'] == 1
    assert report['skitour']['stored'] == 1
    assert report['skitour']['with_facts'] == 1
    assert outings_backfill.report(db)['skitour']['routes']['named'] == 1


def test_three_routes_in_a_row_without_answer_keep_what_was_read(db):
    store(
        db,
        'gulliver',
        *[
            outing(str(i), routes=(HarvestedRoute(str(i), f'R{i}'),))
            for i in (10191, 10192, 10193, 10194)
        ],
    )
    page = GULLIVER_ROUTES.read_text()

    def answer(url, params):
        if params['p'] == 10191:
            return Answer(page)
        return Answer({}, status=500)

    summary = step(db, 'gulliver', Site(answer), fetches=10)

    assert summary['status'] == 'degraded'
    assert db.get(PartnerLookup, ('gulliver', 'route:10191')) is not None
    # the routes without answer are left behind, not asked for ever
    assert cursor(db, 'gulliver') == {'phase': 'fetch', 'after': 10194}


def test_no_route_read_at_all_is_a_site_down_and_keeps_the_cursor(db):
    store(
        db,
        'gulliver',
        *[outing(str(i), routes=(HarvestedRoute(str(i), 'R'),)) for i in (1, 2, 3)],
    )

    summary = step(db, 'gulliver', Site(lambda u, p: Answer({}, 500)), fetches=10)

    assert summary['status'] == 'down'
    assert db.get(BackfillPartnerState, backfill.state_key('gulliver')).cursor is None


def test_without_requests_the_replay_starts_from_the_first_outing(db):
    store(db, 'skitour', outing('1', routes=(HarvestedRoute('10', 'Topo'),)))
    put(db, 'skitour', 'topo:10', {'id': 10, 'denivele': 700, 'start': {}})
    state = backfill._locked_state(db, backfill.state_key('skitour'))
    # a fetch cursor: a page, and a route id that is no outing id
    state.cursor = {'phase': 'fetch', 'page': 5, 'after': 10**9}
    db.commit()

    step(db, 'skitour', Site(lambda *a: None), fetches=0)

    assert route_row(db, 'skitour', '10').facts['height_diff_up'] == 700


def test_a_synthetic_set_is_refused_without_the_switch(db):
    from c2corg_api.partners.transport import FixtureTransport

    class Synthetic(FixtureTransport):
        synthetic = True

        def __init__(self):
            self.calls = []

        @property
        def request_count(self):
            return 0

    store(db, 'gulliver', outing('1', routes=(HarvestedRoute('5', 'R'),)))
    summary = backfill.backfill_routes_source(
        db,
        'gulliver',
        {**SETTINGS, 'partners.allow_synthetic': 'false'},
        NOW,
        transport=Synthetic(),
    )
    assert summary['status'] == 'disabled'


def test_the_report_lists_the_route_sources_even_without_outings_naming_routes(db):
    report = backfill.routes_report(db)

    assert report['skitour']['named'] == 0
    assert report['gulliver']['stored'] == 0


def test_a_removed_gulliver_route_is_remembered_as_empty(db):
    store(db, 'gulliver', outing('1', routes=(HarvestedRoute('1', 'A'),)))
    site = Site(lambda url, params: Answer('', status=404))

    step(db, 'gulliver', site, fetches=5)

    assert db.get(PartnerLookup, ('gulliver', 'route:1')).data == {'empty': True}
