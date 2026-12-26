"""TEMPORARY: the backfill job of the partner outings, on fixtures (no network).

Delete with the other `backfill_*` files (c2corg/v6_api#2763).
"""

import datetime
import json
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from c2corg_api.jobs import backfill_partner_outings as backfill
from c2corg_api.jobs import harvest_partner_outings as harvest
from c2corg_api.models.backfill_partner_state import BackfillPartnerState
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.models.partner_outing import (
    PartnerLookup,
    PartnerOuting,
    PartnerSource,
)
from c2corg_api.partners.adapter import SourceDown
from c2corg_api.partners.backfill_transport import BackfillFixtureTransport
from c2corg_api.partners.model import HarvestedOuting
from c2corg_api.partners.transport import HttpResponse
from c2corg_api.scripts.jobs import backfill_partners as cli

UTC = datetime.UTC
# the day of the recording of the backfill fixtures: no date shift
NOW = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
FLOOR = datetime.date(2026, 10, 1)
HOUR = datetime.timedelta(hours=1)
SETTINGS = {
    'harvest.partners.enabled': 'true',
    'partners.transport': 'fixtures',
    'partners.allow_synthetic': 'true',
}


@pytest.fixture
def db(db_connection):
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


def outings(db, source):
    return db.scalars(select(PartnerOuting).where(PartnerOuting.source == source)).all()


def state(db, source):
    db.expire_all()
    return db.get(BackfillPartnerState, source)


def test_a_step_stores_the_outings_and_its_cursor(db):
    summary = backfill.backfill_source(
        db, 'skitourenportal', SETTINGS, NOW, FLOOR, pages=1
    )
    assert summary['status'] == 'ok'
    assert summary['requests'] == 1
    assert summary['cursor'] == {'state': 0, 'page': 2}
    rows = outings(db, 'skitourenportal')
    assert len(rows) == summary['upserted'] == summary['fetched'] == 3
    assert all(row.date >= FLOOR for row in rows)
    row = state(db, 'skitourenportal')
    assert row.cursor == {'state': 0, 'page': 2}
    assert row.floor == FLOOR
    assert (row.steps, row.requests, row.upserted) == (1, 1, 3)
    assert row.last_status == 'ok' and row.finished_at is None


def test_the_steps_resume_until_done(db):
    first = backfill.backfill_source(
        db, 'skitourenportal', SETTINGS, NOW, FLOOR, pages=1
    )
    second = backfill.backfill_source(
        db, 'skitourenportal', SETTINGS, NOW, FLOOR, pages=20
    )
    assert second['status'] == 'ok'
    assert second['cursor'] == {'state': 5, 'page': 1, 'done': True}
    # the first page is not read again
    assert second['requests'] == 7
    row = state(db, 'skitourenportal')
    assert row.finished_at == NOW
    assert row.steps == 2 and row.requests == 8
    assert row.upserted == first['upserted'] + second['upserted']
    done = backfill.backfill_source(db, 'skitourenportal', SETTINGS, NOW, FLOOR)
    assert done['status'] == 'done' and done['requests'] == 0
    assert state(db, 'skitourenportal').steps == 2


def test_the_harvest_state_is_left_alone(db):
    before = (
        db.scalar(select(func.count()).select_from(PartnerSource)),
        db.scalar(select(func.count()).select_from(HarvestSource)),
    )
    backfill.backfill_source(
        db, 'gipfelbuch', SETTINGS, NOW, datetime.date(2026, 11, 22)
    )
    after = (
        db.scalar(select(func.count()).select_from(PartnerSource)),
        db.scalar(select(func.count()).select_from(HarvestSource)),
    )
    assert before == after
    assert db.get(PartnerSource, 'gipfelbuch') is None


def test_the_lookups_are_shared_with_the_harvest(db):
    backfill.backfill_source(
        db, 'gipfelbuch', SETTINGS, NOW, datetime.date(2026, 11, 22), details=2
    )
    keys = db.scalars(
        select(PartnerLookup.key).where(PartnerLookup.source == 'gipfelbuch')
    ).all()
    assert len([k for k in keys if k.startswith('summit:')]) == 2


def test_an_outing_of_the_harvest_is_updated_not_duplicated(db):
    summary = backfill.backfill_source(
        db, 'skitourenportal', SETTINGS, NOW, FLOOR, pages=1
    )
    row = outings(db, 'skitourenportal')[0]
    first_seen, row_id = row.first_seen_at, row.id
    harvested = HarvestedOuting(
        source='skitourenportal',
        external_id=row.external_id,
        url=row.url,
        title='An older title',
        date=row.date,
        activities=('skitouring',),
    )
    harvest.upsert_outings(db, [harvested], NOW - datetime.timedelta(days=1))
    db.commit()
    backfill.reset_sources(db, ['skitourenportal'])
    again = backfill.backfill_source(
        db, 'skitourenportal', SETTINGS, NOW, FLOOR, pages=1
    )
    assert again['upserted'] == summary['upserted']
    db.expire_all()
    rows = outings(db, 'skitourenportal')
    assert len(rows) == summary['upserted']
    same = db.get(PartnerOuting, row_id)
    assert same.title == row.title != 'An older title'
    assert same.first_seen_at == first_seen


def test_a_failed_step_keeps_the_cursor_and_stores_nothing(db):
    backfill.backfill_source(db, 'skitourenportal', SETTINGS, NOW, FLOOR, pages=1)
    count = len(outings(db, 'skitourenportal'))

    class Down:
        request_count = 1

        def get(self, url, *, params=None, headers=None):
            raise SourceDown(f'HTTP 503 from {url}')

    summary = backfill.backfill_source(
        db, 'skitourenportal', SETTINGS, NOW, FLOOR, transport=Down()
    )
    assert summary['status'] == 'down'
    assert summary['upserted'] == 0
    row = state(db, 'skitourenportal')
    assert row.cursor == {'state': 0, 'page': 2}
    assert row.last_status == 'down' and 'HTTP 503' in row.last_detail
    assert row.steps == 2
    assert len(outings(db, 'skitourenportal')) == count


def test_a_first_step_that_fails_records_it(db):
    class Down:
        request_count = 1

        def get(self, url, *, params=None, headers=None):
            raise SourceDown('timeout')

    summary = backfill.backfill_source(
        db, 'onice', SETTINGS, NOW, FLOOR, transport=Down()
    )
    assert summary['status'] == 'down'
    row = state(db, 'onice')
    assert row.cursor is None and row.last_status == 'down'


def test_synthetic_fixtures_need_the_switch(db):
    settings = {**SETTINGS, 'partners.allow_synthetic': 'false'}
    summary = backfill.backfill_source(db, 'skitour', settings, NOW, FLOOR)
    assert summary['status'] == 'disabled'
    assert outings(db, 'skitour') == []


def test_skitour_on_the_fixtures(db):
    summary = backfill.backfill_source(
        db, 'skitour', SETTINGS, NOW, datetime.date(2025, 1, 1)
    )
    # recorded on 2026-11-25: dates shifted by 3 days, as the harvest does
    assert summary['status'] == 'ok'
    assert summary['cursor']['done'] is True
    old = db.scalar(
        select(PartnerOuting).where(
            PartnerOuting.source == 'skitour', PartnerOuting.external_id == '188918'
        )
    )
    assert old.date == datetime.date(2025, 12, 16)


def test_a_source_held_by_another_step_is_skipped(db):
    with patch.object(backfill, '_locked_state', return_value=None):
        summary = backfill.backfill_source(db, 'onice', SETTINGS, NOW, FLOOR)
    assert summary['status'] == 'busy'


def test_the_secrets_are_masked(db, monkeypatch):
    monkeypatch.setenv('SKITOUR_API_KEY', 'sekret-key')

    class Leaky:
        request_count = 1

        def get(self, url, *, params=None, headers=None):
            raise SourceDown(f'timeout on {url}?cle={headers["cle"]}')

    settings = {**SETTINGS, 'partners.transport': 'http'}
    summary = backfill.backfill_source(
        db, 'skitour', settings, NOW, FLOOR, transport=Leaky()
    )
    assert summary['status'] == 'down'
    assert 'sekret-key' not in summary['detail']
    assert 'sekret-key' not in state(db, 'skitour').last_detail


def test_backfill_partner_outings_runs_steps(db_connection):
    lines = []
    summaries = backfill.backfill_partner_outings(
        SETTINGS,
        ['skitourenportal', 'onice'],
        floor=FLOOR,
        steps=3,
        pages=4,
        details=0,
        now=NOW,
        progress=lines.append,
    )
    assert lines[:2] == [
        'skitourenportal: step starts',
        backfill.describe(summaries[0]),
    ]
    by_source = {}
    for summary in summaries:
        by_source.setdefault(summary['source'], []).append(summary['status'])
    # skitourenportal: 8 pages, done in the second step; onice: 5 pages
    assert by_source == {'skitourenportal': ['ok', 'ok'], 'onice': ['ok', 'ok']}


def test_no_source_is_started_once_the_run_is_out_of_time(db_connection):
    lines = []
    summaries = backfill.backfill_partner_outings(
        SETTINGS,
        ['skitourenportal', 'onice'],
        floor=FLOOR,
        now=NOW,
        budget_s=-1,
        progress=lines.append,
    )
    assert summaries == []
    assert lines == ['skitourenportal: not started, out of time']


def test_the_source_waiting_the_longest_goes_first(db):
    db.add(BackfillPartnerState(source='skitourenportal', last_run_at=NOW))
    db.add(BackfillPartnerState(source='onice', last_run_at=NOW - 2 * HOUR))
    db.commit()
    sources = ['skitour', 'skitourenportal', 'onice']
    # never run first (ties keep their order), then the oldest step
    assert backfill._longest_waiting_first(sources) == [
        'skitour',
        'onice',
        'skitourenportal',
    ]


def test_the_sources_to_backfill(monkeypatch):
    monkeypatch.delenv('PARTNERS_BACKFILL_SOURCES', raising=False)
    on = {'harvest.partners.enabled': 'true'}
    assert backfill.backfill_sources(on) == []
    assert backfill.backfill_sources(on, ['all']) == list(backfill.BACKFILLERS)
    off = {**on, 'harvest.partners.onice.enabled': 'false'}
    assert backfill.backfill_sources(off, ['onice', 'bivouak']) == ['bivouak']
    assert backfill.backfill_sources(off, ['onice'], force=True) == ['onice']
    monkeypatch.setenv('PARTNERS_BACKFILL_SOURCES', 'gipfelbuch,skitour')
    assert backfill.backfill_sources(on) == ['skitour', 'gipfelbuch']
    with pytest.raises(ValueError, match='nowhere'):
        backfill.backfill_sources(on, ['nowhere'])


def test_the_default_floor(monkeypatch):
    monkeypatch.delenv('PARTNERS_BACKFILL_FLOOR', raising=False)
    today = datetime.date(2026, 11, 28)
    floors = {
        name: backfill.configured_floor({}, today, name)
        for name in backfill.BACKFILLERS
    }
    assert floors == {
        'skitour': datetime.date(2019, 9, 1),
        'gulliver': datetime.date(2019, 9, 1),
        'bivouak': datetime.date(2022, 9, 1),
        'gipfelbuch': datetime.date(2022, 9, 1),
        'skitourenportal': datetime.date(2022, 9, 1),
        'onice': datetime.date(2022, 9, 1),
    }
    # a floor set is the floor of every source
    monkeypatch.setenv('PARTNERS_BACKFILL_FLOOR', '2020-01-01')
    for name in ('skitour', 'onice'):
        assert backfill.configured_floor({}, today, name) == datetime.date(2020, 1, 1)


class Seasons:
    """A skitour.fr with no outing, or down; `asked`: the seasons it was asked."""

    request_count = 0

    def __init__(self, down=False):
        self.down, self.asked = down, []

    def get(self, url, *, params=None, headers=None):
        if url.endswith('/api/topos'):
            return HttpResponse(404, {}, b'', url)
        if self.down:
            raise SourceDown(f'HTTP 503 from {url}')
        self.asked.append(params['a'])
        return HttpResponse(200, {}, b'[]', url)


def done_walk(db, source, floor, cursor):
    db.add(
        BackfillPartnerState(
            source=source, cursor=cursor, floor=floor, finished_at=NOW - HOUR
        )
    )
    db.commit()


OLD_FLOOR = datetime.date(2022, 9, 1)
NEW_FLOOR = datetime.date(2019, 9, 1)
SKITOUR_DONE = {'season': 2022, 'page': 1, 'done': True}


def test_a_done_skitour_walk_goes_on_to_a_lower_floor(db, monkeypatch):
    monkeypatch.setenv('SKITOUR_API_KEY', 'key')
    done_walk(db, 'skitour', OLD_FLOOR, SKITOUR_DONE)
    transport = Seasons()
    summary = backfill.backfill_source(
        db, 'skitour', SETTINGS, NOW, NEW_FLOOR, pages=2, transport=transport
    )
    assert summary['status'] == 'ok'
    assert transport.asked == [2022, 2021]
    row = state(db, 'skitour')
    assert row.cursor == {'season': 2020, 'page': 1}
    assert row.floor == NEW_FLOOR and row.finished_at is None

    transport = Seasons()
    backfill.backfill_source(
        db, 'skitour', SETTINGS, NOW, NEW_FLOOR, transport=transport
    )
    assert transport.asked == [2020]
    row = state(db, 'skitour')
    assert row.cursor == {'season': 2019, 'page': 1, 'done': True}
    assert row.finished_at == NOW


def test_a_rewound_walk_stays_so_after_a_failed_step(db, monkeypatch):
    monkeypatch.setenv('SKITOUR_API_KEY', 'key')
    done_walk(db, 'skitour', OLD_FLOOR, SKITOUR_DONE)
    summary = backfill.backfill_source(
        db, 'skitour', SETTINGS, NOW, NEW_FLOOR, transport=Seasons(down=True)
    )
    assert summary['status'] == 'down'
    row = state(db, 'skitour')
    assert row.cursor == {'season': 2022, 'page': 1}
    assert row.floor == NEW_FLOOR and row.finished_at is None
    transport = Seasons()
    backfill.backfill_source(
        db, 'skitour', SETTINGS, NOW, NEW_FLOOR, transport=transport
    )
    assert transport.asked == [2022, 2021, 2020]


@pytest.mark.parametrize('floor', [OLD_FLOOR, datetime.date(2023, 9, 1)])
def test_a_done_walk_stays_done_unless_the_floor_goes_down(db, floor):
    done_walk(db, 'skitour', OLD_FLOOR, SKITOUR_DONE)
    summary = backfill.backfill_source(db, 'skitour', SETTINGS, NOW, floor)
    assert summary['status'] == 'done' and summary['requests'] == 0
    assert state(db, 'skitour').cursor == SKITOUR_DONE


def test_the_other_walks_stay_done_with_a_lower_floor(db):
    done_walk(db, 'onice', OLD_FLOOR, {'type': 9, 'start': 0, 'done': True})
    summary = backfill.backfill_source(db, 'onice', SETTINGS, NOW, NEW_FLOOR)
    assert summary['status'] == 'done' and summary['requests'] == 0


@pytest.mark.parametrize('details', [4, 40], ids=['part way', 'done'])
def test_gulliver_reads_the_older_reports_of_the_routes_passed(db, details):
    backfill.backfill_source(db, 'gulliver', SETTINGS, NOW, OLD_FLOOR, details=details)
    first = {o.external_id for o in outings(db, 'gulliver')}
    assert '10' not in first and '30' in first
    # saurel-cima, passed or started, has a report of January 2019 (number 10)
    summary = backfill.backfill_source(
        db, 'gulliver', SETTINGS, NOW, datetime.date(2019, 1, 1)
    )
    assert summary['status'] == 'ok'
    assert summary['cursor']['done'] is True
    # nothing stored is asked again
    assert summary['skipped']['already_stored'] == len(first)
    stored = sorted(o.external_id for o in outings(db, 'gulliver'))
    assert stored == ['10', '11', '12', '13', '20', '30']
    assert summary['upserted'] == 6 - len(first)


def test_the_scheduler_job_only_when_configured(monkeypatch):
    monkeypatch.delenv('PARTNERS_BACKFILL_SOURCES', raising=False)
    scheduler = MagicMock()
    backfill.register_backfill_job(scheduler, {'harvest.partners.enabled': 'true'})
    scheduler.add_job.assert_not_called()
    monkeypatch.setenv('PARTNERS_BACKFILL_SOURCES', 'all')
    monkeypatch.setenv('PARTNERS_BACKFILL_EVERY_MINUTES', '30')
    backfill.register_backfill_job(scheduler, {'harvest.partners.enabled': 'true'})
    kwargs = scheduler.add_job.call_args.kwargs
    assert kwargs['id'] == 'backfill_partner_outings'
    assert kwargs['minutes'] == 30 and kwargs['max_instances'] == 1


def test_the_scheduler_registers_it(monkeypatch):
    from c2corg_api import jobs

    monkeypatch.setenv('PARTNERS_BACKFILL_SOURCES', 'onice')
    added = []
    scheduler = MagicMock()
    scheduler.add_job.side_effect = lambda *a, **k: added.append(k.get('id'))
    with (
        patch.object(jobs, 'BackgroundScheduler', return_value=scheduler),
        patch.object(jobs.atexit, 'register'),
    ):
        jobs.configure_scheduler_from_config({'harvest.partners.enabled': 'true'})
    assert 'backfill_partner_outings' in added


def test_the_command_line(db_connection, capsys, monkeypatch):
    monkeypatch.setattr(cli, 'setup_logging', lambda uri: None)
    monkeypatch.setattr(cli, 'get_appsettings', lambda uri, options: SETTINGS)
    monkeypatch.setattr(cli, 'engine_from_config', lambda *a: None)
    monkeypatch.setattr(cli.DBSession, 'configure', lambda **kw: None)
    code = cli.main(
        ['x', 'test.ini', '--sources', 'skitourenportal', '--floor', '2026-10-01']
    )
    assert code == 0
    assert 'skitourenportal: ok' in capsys.readouterr().out
    assert cli.main(['x', 'test.ini', '--status']) == 0
    status = json.loads(capsys.readouterr().out)['skitourenportal']
    assert status['status'] == 'ok' and status['outings'] >= 3
    assert cli.main(['x', 'test.ini', '--sources', 'nowhere']) == 2


def test_skitour_keeps_the_routes_the_gpx_link_and_the_report_counts_them(db):
    backfill.backfill_source(db, 'skitour', SETTINGS, NOW, datetime.date(2025, 1, 1))
    with_topo = db.scalar(
        select(PartnerOuting).where(
            PartnerOuting.source == 'skitour', PartnerOuting.external_id == '188918'
        )
    )
    assert with_topo.routes == [
        {'id': '4521', 'title': 'Mont Charvin par le versant sud'}
    ]
    assert with_topo.gpx_url.endswith('/sorties/gpx/188918.gpx')
    # a topo-less outing: read, none
    assert (
        db.scalar(
            select(PartnerOuting.routes).where(
                PartnerOuting.source == 'skitour', PartnerOuting.external_id == '188917'
            )
        )
        == []
    )
    skitour = backfill.report(db)['skitour']
    assert skitour['done'] and skitour['outings'] >= 2
    assert skitour['with_routes'] >= 1 and skitour['routes_unread'] == 0
    assert skitour['with_gpx'] >= 1 and skitour['tracks_pending'] == skitour['with_gpx']
    assert backfill.report(db)['onice']['status'] is None


def test_the_tracks_of_the_backfilled_outings_are_read_after_the_steps(db_connection):
    counts = {'ok': 2, 'failed': 0, 'invalid': 0}
    seen = {}

    def fake_harvest(session, adapter_cls, transport, now, settings):
        seen['budget'] = transport.rate.max_requests_per_run
        seen['interval'] = transport.rate.min_interval_s
        return counts

    settings = {**SETTINGS, 'partners.transport': 'http'}
    with (
        patch.object(backfill, 'harvest_tracks', fake_harvest),
        Session(db_connection, join_transaction_mode='create_savepoint') as session,
        patch.object(backfill.DBSession, 'get_bind', return_value=db_connection),
    ):
        # no state row yet: the files are read, nothing to count
        assert backfill.backfill_tracks(settings, 'skitour', NOW, per_run=7) == counts
        assert seen == {'budget': 7, 'interval': backfill.DEFAULT_TRACKS_INTERVAL_S}
        session.add(BackfillPartnerState(source='skitour'))
        session.flush()
        backfill.backfill_tracks(settings, 'skitour', NOW, per_run=7)
        assert session.get(BackfillPartnerState, 'skitour').tracks == 2
        # no tracks for this source, or the phase is off
        assert backfill.backfill_tracks(settings, 'onice', NOW) is None
        assert backfill.backfill_tracks(settings, 'skitour', NOW, per_run=0) is None


def test_the_endpoint_reports_every_source(client):
    answer = client.get('/partner-outings/backfill', status=200).json
    assert set(answer['sources']) == set(backfill.BACKFILLERS)


def test_gulliver_asks_nothing_about_the_reports_already_stored(db):
    first = backfill.backfill_source(db, 'gulliver', SETTINGS, NOW, FLOOR)
    assert first['status'] == 'ok' and first['cursor']['done']
    rows = outings(db, 'gulliver')
    assert len(rows) == first['upserted'] == 5
    assert all(row.texts['narrative'] for row in rows)

    backfill.reset_sources(db, ['gulliver'])
    second = backfill.backfill_source(db, 'gulliver', SETTINGS, NOW, FLOOR)
    assert second['status'] == 'ok' and second['upserted'] == 0
    assert second['skipped']['already_stored'] == 5
    # the list of the routes is cached: the route pages only
    assert second['requests'] == 4


@pytest.mark.parametrize(
    ('down', 'counted'),
    [('/13/', 'report_unread'), ('/itinerari/punta-nuova/', 'route_unread')],
)
def test_a_gulliver_step_that_goes_past_a_failed_request_is_degraded(db, down, counted):
    class Broken(BackfillFixtureTransport):
        def get(self, url, *, params=None, headers=None):
            if url.endswith(down):
                raise SourceDown(f'HTTP 500 from {url}')
            return super().get(url, params=params, headers=headers)

    transport = Broken(backfill.DEFAULT_FIXTURES_DIR, 'gulliver')
    summary = backfill.backfill_source(
        db, 'gulliver', SETTINGS, NOW, FLOOR, transport=transport
    )
    assert summary['status'] == 'degraded'
    assert summary['detail'] == '0 items failed to parse, 1 lookups failed'
    assert summary['skipped'][counted] == 1
    assert summary['upserted'] == 4  # one of the 5 is lost
    assert summary['cursor']['done'] is True  # the walk went past it
    assert state(db, 'gulliver').last_status == 'degraded'


@pytest.mark.parametrize(
    ('name', 'same_host'), [('gulliver', True), ('skitourenportal', False)]
)
def test_gulliver_is_not_followed_to_another_site(db, monkeypatch, name, same_host):
    transport = backfill.backfill_transport
    asked = []

    def spy(*args, same_host_redirects=False):
        asked.append(same_host_redirects)
        return transport(*args)

    monkeypatch.setattr(backfill, 'backfill_transport', spy)
    backfill.backfill_source(db, name, SETTINGS, NOW, FLOOR, pages=1)
    assert asked == [same_host]
