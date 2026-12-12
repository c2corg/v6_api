"""The partner outings job, with fake adapters (no network, no real source)."""

import dataclasses
import datetime
import json
import math
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from c2corg_api import jobs
from c2corg_api.jobs import harvest_partner_outings as job
from c2corg_api.models.area import Area
from c2corg_api.models.document import DocumentGeometry
from c2corg_api.models.partner_outing import (
    PartnerLookup,
    PartnerOuting,
    PartnerSource,
)
from c2corg_api.partners.adapter import (
    ParseError,
    SourceBlocked,
    SourceDisabled,
    SourceDown,
    require_secrets,
)
from c2corg_api.partners.lookups import MemoryLookupCache
from c2corg_api.partners.model import (
    FetchResult,
    HarvestedOuting,
    HarvestedRoute,
    RateLimit,
)
from c2corg_api.partners.sources import REGISTRY
from c2corg_api.partners.transport import FixtureTransport

UTC = datetime.UTC
NOW = datetime.datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
TODAY = NOW.date()


def only(*names):
    """Return the switches of these partner sources only."""
    return {
        'harvest.partners.enabled': 'false',
        **{f'harvest.partners.{name}.enabled': 'true' for name in names},
    }


SETTINGS = {
    'harvest.partners.enabled': 'false',
    'partners.interval_minutes': '15',
    # not the default (empty: kept forever): a retention, to test the purge
    'partners.retention_days': '31',
    'partners.transport': 'http',
    'partners.fixtures_dir': '',
    'partners.allow_synthetic': 'true',
}
EARTH = 6378137.0


def lonlat(x, y):
    """Convert web mercator coordinates to WGS 84."""
    return (
        math.degrees(x / EARTH),
        math.degrees(math.atan(math.sinh(y / EARTH))),
    )


def outing(external_id='1', source='fake', **kwargs):
    values = {
        'source': source,
        'external_id': external_id,
        'url': f'https://fake.example/{external_id}',
        'title': 'Trip',
        'date': TODAY - datetime.timedelta(days=1),
        'activities': ('skitouring',),
    }
    return HarvestedOuting(**{**values, **kwargs})


class FakeTransport:
    """A transport that is not a fixture transport: the http mode."""

    request_count = 3


def make_adapter(name='fake', fetch=None, secrets=()):
    """Build an adapter whose `fetch` is the given function."""
    calls = []

    class FakeAdapter:
        required_secrets = secrets
        site_name = f'{name}.example'
        site_url = f'https://{name}.example'
        rate = RateLimit(0, 10, 5)

        def fetch(self, ctx):
            calls.append(ctx)
            require_secrets(ctx, self.required_secrets)
            return fetch(ctx)

    FakeAdapter.name = name
    adapter = FakeAdapter()
    adapter.calls = calls
    return adapter


@pytest.fixture
def db(db_connection):
    """A session whose commits and rollbacks stay in the test's transaction."""
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


@pytest.fixture
def fake_registry(monkeypatch):
    def register(*adapters):
        for adapter in adapters:
            monkeypatch.setitem(REGISTRY, adapter.name, type(adapter))

    return register


def run(db, adapter, now=NOW, settings=SETTINGS, transport=None, lookups=None):
    return job.run_source(
        db,
        adapter,
        transport or FakeTransport(),
        lookups or MemoryLookupCache(),
        now,
        settings,
    )


def source_row(db, name='fake'):
    db.expire_all()
    return db.get(PartnerSource, name)


def outings_of(db, source='fake'):
    db.expire_all()
    return db.scalars(
        select(PartnerOuting)
        .where(PartnerOuting.source == source)
        .order_by(PartnerOuting.external_id)
    ).all()


# ---------------------------------------------------------------- settings


def test_partners_enabled():
    # the switches of c2corg_api.harvest: the group, else harvest.enabled
    assert job.partners_enabled({'harvest.partners.enabled': 'true'})
    assert job.partners_enabled({'harvest.partners.enabled': ' True '})
    assert job.partners_enabled({'harvest.enabled': 'true'})
    assert not job.partners_enabled(
        {'harvest.enabled': 'true', 'harvest.partners.enabled': 'false'}
    )
    assert not job.partners_enabled({'harvest.partners.enabled': 'false'})
    assert not job.partners_enabled({})


def test_enabled_sources_follow_the_switches(fake_registry):
    fake_registry(make_adapter('fake'), make_adapter('other'))
    assert job.enabled_sources(only('fake', 'other', 'unknown')) == ['fake', 'other']
    assert job.enabled_sources(only()) == []
    # one source switched off in a group switched on
    settings = {
        'harvest.partners.enabled': 'true',
        'harvest.partners.skitour.enabled': 'false',
    }
    assert 'skitour' not in job.enabled_sources(settings)
    assert {'gulliver', 'fake', 'other'} <= set(job.enabled_sources(settings))


def test_transport_for(tmp_path):
    adapter = make_adapter()
    transport = job.transport_for(type(adapter), {'partners.transport': 'http'})
    assert type(transport).__name__ == 'HttpTransport'
    assert type(job.transport_for(type(adapter), {})).__name__ == 'HttpTransport'

    (tmp_path / 'fake').mkdir()
    (tmp_path / 'fake' / 'manifest.json').write_text(
        json.dumps({'source': 'fake', 'recorded_at': '2026-11-10', 'entries': []})
    )
    transport = job.transport_for(
        type(adapter),
        {'partners.transport': 'fixtures', 'partners.fixtures_dir': str(tmp_path)},
    )
    assert isinstance(transport, FixtureTransport)
    assert transport.rate is type(adapter).rate

    with pytest.raises(ValueError):
        job.transport_for(type(adapter), {'partners.transport': 'carrier pigeon'})


# ------------------------------------------------------------------ upsert


def test_route_facts_are_stored_and_survive_a_read_without_them(db):
    facts = {'elevation_max': 1176, 'ratings': {'global_rating': 'AD'}}
    route = HarvestedRoute('508', 'Madonna', url='https://x.example/r/', facts=facts)
    now = datetime.datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    job.upsert_outings(db, [outing(routes=(route,))], now)
    db.commit()
    assert outings_of(db)[0].routes[0]['facts'] == facts

    # a read whose route page was not read (budget spent): the facts stay
    bare = HarvestedRoute('508', 'Madonna (renamed)')
    job.upsert_outings(db, [outing(routes=(bare,))], now)
    db.commit()
    entry = outings_of(db)[0].routes[0]
    assert entry['title'] == 'Madonna (renamed)'
    assert entry['facts'] == facts

    # another route of the outing has none to keep; a new read replaces them
    other = HarvestedRoute('509', 'Other')
    newer = HarvestedRoute('508', 'Madonna', facts={'elevation_max': 1200})
    job.upsert_outings(db, [outing(routes=(newer, other))], now)
    db.commit()
    first, second = outings_of(db)[0].routes
    assert first['facts'] == {'elevation_max': 1200}
    assert 'facts' not in second


def test_upsert_is_idempotent_and_keeps_first_seen_at(db):
    first = datetime.datetime(2026, 11, 20, 8, 0, tzinfo=UTC)
    ids = job.upsert_outings(db, [outing(title='Old title')], first)
    db.commit()
    assert len(ids) == 1
    row = outings_of(db)[0]
    first_seen = row.first_seen_at
    assert row.fetched_at == first

    later = first + datetime.timedelta(hours=5)
    changed = outing(
        title='New title', author='Jo', orientations=('N', 'NE'), snow={'depth': 40}
    )
    assert job.upsert_outings(db, [changed], later) == ids
    db.commit()
    rows = outings_of(db)
    assert len(rows) == 1
    assert rows[0].id == ids[0]
    assert rows[0].title == 'New title'
    assert rows[0].author == 'Jo'
    assert rows[0].orientations == ['N', 'NE']
    assert rows[0].snow == {'depth': 40}
    assert rows[0].first_seen_at == first_seen
    assert rows[0].fetched_at == later


def test_upsert_columns(db):
    o = outing(
        activities=('skitouring', 'snow_ice_mixed'),
        ski_rating_min='2.1',
        ski_rating_max='3.2',
        rating_raw='3.2',
        rating_system='c2c_ski',
        steep=True,
        elevation_max=3100,
        height_diff_up=1200,
        lang='fr',
        lon=6.0,
        lat=45.0,
        geom_quality='summit',
    )
    job.upsert_outings(db, [o], NOW)
    row = outings_of(db)[0]
    assert row.activities == ['skitouring', 'snow_ice_mixed']
    assert (row.ski_rating_min, row.ski_rating_max) == ('2.1', '3.2')
    assert row.steep is True
    assert row.geom_quality == 'summit'
    x, y = db.execute(
        select(
            job.func.ST_X(PartnerOuting.geom), job.func.ST_Y(PartnerOuting.geom)
        ).where(PartnerOuting.id == row.id)
    ).one()
    assert x == pytest.approx(667916.9, abs=1)
    assert y == pytest.approx(5621521.5, abs=1)

    # an outing without coordinates has no geometry, even after an update
    job.upsert_outings(db, [dataclasses.replace(o, lon=None, lat=None)], NOW)
    row = outings_of(db)[0]
    assert (
        db.scalar(select(PartnerOuting.geom).where(PartnerOuting.id == row.id)) is None
    )


def test_upsert_batches_and_duplicates(db, monkeypatch):
    monkeypatch.setattr(job, 'BATCH_SIZE', 2)
    outings = [outing(str(i)) for i in range(5)]
    # the same item twice in one fetch: the last one wins, no error
    outings.append(outing('0', title='Last'))
    ids = job.upsert_outings(db, outings, NOW)
    assert len(ids) == 5
    rows = outings_of(db)
    assert [r.external_id for r in rows] == ['0', '1', '2', '3', '4']
    assert rows[0].title == 'Last'
    assert job.upsert_outings(db, [], NOW) == []


def test_same_external_id_in_two_sources(db):
    job.upsert_outings(db, [outing('1'), outing('1', source='other')], NOW)
    assert len(outings_of(db)) == 1
    assert len(outings_of(db, 'other')) == 1


# ------------------------------------------------------------------- areas


@pytest.fixture
def areas(db):
    """Two overlapping areas and a redirected one; points inside and outside."""

    def make(x0, y0, x1, y1, redirects_to=None):
        area = Area(area_type='range')
        area.geometry = DocumentGeometry(
            geom_detail=(
                f'SRID=3857;POLYGON(({x0} {y0},{x0} {y1},{x1} {y1},'
                f'{x1} {y0},{x0} {y0}))'
            )
        )
        area.redirects_to = redirects_to
        db.add(area)
        db.flush()
        return area

    big = make(668000, 5728000, 690000, 5746000)
    small = make(670000, 5730000, 675000, 5735000)
    redirected = make(668000, 5728000, 690000, 5746000, redirects_to=big.document_id)
    return {
        'big': big.document_id,
        'small': small.document_id,
        'redirected': redirected.document_id,
        'in_both': lonlat(672000, 5732000),
        'in_big': lonlat(685000, 5740000),
        'outside': lonlat(600000, 5600000),
    }


def test_assign_areas(db, areas):
    both = outing('both', lon=areas['in_both'][0], lat=areas['in_both'][1])
    big = outing('big', lon=areas['in_big'][0], lat=areas['in_big'][1])
    out = outing('out', lon=areas['outside'][0], lat=areas['outside'][1])
    nowhere = outing('nowhere')
    ids = job.upsert_outings(db, [both, big, out, nowhere], NOW)
    job.assign_areas(db, ids[:3])
    rows = {r.external_id: r for r in outings_of(db)}
    assert rows['both'].area_ids == sorted([areas['big'], areas['small']])
    assert rows['big'].area_ids == [areas['big']]
    assert rows['out'].area_ids == []
    assert rows['nowhere'].area_ids == []
    # the redirected area is ignored
    assert areas['redirected'] not in rows['both'].area_ids


def test_assign_areas_only_the_given_ids(db, areas):
    ids = job.upsert_outings(
        db,
        [
            outing('a', lon=areas['in_big'][0], lat=areas['in_big'][1]),
            outing('b', lon=areas['in_big'][0], lat=areas['in_big'][1]),
        ],
        NOW,
    )
    job.assign_areas(db, ids[:1])
    rows = {r.external_id: r for r in outings_of(db)}
    assert rows['a'].area_ids == [areas['big']]
    assert rows['b'].area_ids == []
    job.assign_areas(db, [])
    job.assign_areas(db)
    rows = {r.external_id: r for r in outings_of(db)}
    assert rows['b'].area_ids == [areas['big']]


def test_assign_areas_all_recomputes(db, areas):
    job.upsert_outings(
        db, [outing('a', lon=areas['in_both'][0], lat=areas['in_both'][1])], NOW
    )
    job.assign_areas(db)
    assert outings_of(db)[0].area_ids == sorted([areas['big'], areas['small']])
    # an area is edited: its polygon no longer contains the point
    small = db.get(Area, areas['small'])
    small.geometry.geom_detail = 'SRID=3857;POLYGON((0 0,0 1,1 1,1 0,0 0))'
    db.flush()
    job.assign_areas(db)
    assert outings_of(db)[0].area_ids == [areas['big']]


def test_reupsert_resets_the_areas_of_a_moved_outing(db, areas):
    o = outing('a', lon=areas['in_both'][0], lat=areas['in_both'][1])
    ids = job.upsert_outings(db, [o], NOW)
    job.assign_areas(db, ids)
    moved = dataclasses.replace(o, lon=areas['outside'][0], lat=areas['outside'][1])
    ids = job.upsert_outings(db, [moved], NOW)
    job.assign_areas(db, ids)
    assert outings_of(db)[0].area_ids == []


# ------------------------------------------------------------------- purge


def test_purge(db, areas):
    old = TODAY - datetime.timedelta(days=32)
    limit = TODAY - datetime.timedelta(days=31)
    lon, lat = areas['in_big']
    job.upsert_outings(
        db,
        [
            outing('old', date=old),
            outing('limit', date=limit, lon=lon, lat=lat),
            outing('new', lon=lon, lat=lat),
        ],
        NOW,
    )
    assert job.purge_partner_outings(db, NOW, 31) == 1
    rows = {r.external_id: r for r in outings_of(db)}
    assert sorted(rows) == ['limit', 'new']
    # the areas of the remaining rows are recomputed
    assert rows['new'].area_ids == [areas['big']]
    assert job.purge_partner_outings(db, NOW, 31) == 0
    assert job.purge_partner_outings(db, NOW, 0) == 2


def test_purge_job(db, db_connection):
    job.upsert_outings(
        db, [outing('old', date=TODAY - datetime.timedelta(days=40))], NOW
    )
    db.commit()
    job.purge_partner_outings_job(SETTINGS)
    assert outings_of(db) == []


def test_upsert_stores_the_gpx_link_and_the_texts(db):
    texts = {'narrative': 'Bella gita', 'access': 'Strada ok'}
    gpx = 'https://www.gulliver.it/wp-content/uploads/2026/11/a.gpx'
    job.upsert_outings(db, [outing('t', gpx_url=gpx, texts=texts)], NOW)
    (row,) = outings_of(db)
    assert (row.gpx_url, row.texts) == (gpx, texts)
    # updated, and cleared, like the other fields
    job.upsert_outings(db, [outing('t')], NOW)
    (row,) = outings_of(db)
    assert (row.gpx_url, row.texts) == (None, None)


@pytest.mark.parametrize('days', ['', '0', None])
def test_no_retention_keeps_the_outings_forever(db, db_connection, days):
    """The default (`partners_retention=""`): no outing is ever purged."""
    settings = {**SETTINGS, 'partners.retention_days': days}
    assert job._retention_days(settings) is None
    job.upsert_outings(
        db, [outing('old', date=TODAY - datetime.timedelta(days=400))], NOW
    )
    db.commit()
    assert job.purge_partner_outings(db, NOW, None) == 0
    job.purge_partner_outings_job(settings)
    assert len(outings_of(db)) == 1


def put_lookup(db, key, days_old):
    db.add(
        PartnerLookup(
            source='fake',
            key=key,
            data={'k': key},
            fetched_at=datetime.datetime.now(UTC) - datetime.timedelta(days=days_old),
        )
    )
    db.flush()


def lookup_keys(db):
    db.expire_all()
    return sorted(db.scalars(select(PartnerLookup.key)))


def test_purge_lookups(db):
    put_lookup(db, 'old', 31)
    put_lookup(db, 'recent', 29)
    assert job.purge_partner_lookups(db, datetime.datetime.now(UTC), 30) == 1
    assert lookup_keys(db) == ['recent']


def test_purge_job_also_purges_the_lookups(db, db_connection):
    put_lookup(db, 'old', 31)
    put_lookup(db, 'recent', 1)
    put_lookup(db, 'middle', 10)
    db.commit()
    job.purge_partner_outings_job(SETTINGS)
    assert lookup_keys(db) == ['middle', 'recent']
    # the retention is a setting (30 days by default)
    job.purge_partner_outings_job({**SETTINGS, 'partners.lookup_retention_days': '5'})
    assert lookup_keys(db) == ['recent']


# ------------------------------------------------------------------ lookups


def test_db_lookup_cache(db):
    cache = job.DbLookupCache(db, 'fake')
    other = job.DbLookupCache(db, 'other')
    assert cache.get('route:1') is None
    cache.put('route:1', {'name': 'Col', 'alt': [1, 2]})
    assert cache.get('route:1') == {'name': 'Col', 'alt': [1, 2]}
    # an update replaces the data
    cache.put('route:1', {'name': 'Col du Lac'})
    assert cache.get('route:1') == {'name': 'Col du Lac'}
    assert db.scalar(select(job.func.count()).select_from(PartnerLookup)) == 1
    # per source
    assert other.get('route:1') is None


# ----------------------------------------------------------- health, status


def ok_fetch(ctx):
    return FetchResult([outing('1'), outing('2')], cursor={'page': 2})


def test_status_ok(db):
    adapter = make_adapter(fetch=ok_fetch)
    assert run(db, adapter) == 'ok'
    row = source_row(db)
    assert row.status == 'ok'
    assert row.status_detail is None
    assert row.last_run_at == NOW
    assert row.last_success_at == NOW
    assert row.last_error_at is None
    assert row.consecutive_failures == 0
    assert row.last_fetched == 2
    assert row.last_upserted == 2
    assert row.last_requests == 3
    assert row.last_duration_ms >= 0
    assert row.last_skipped == {}
    assert row.cursor == {'page': 2}
    assert [o.external_id for o in outings_of(db)] == ['1', '2']


def raises(exception):
    def fetch(ctx):
        raise exception

    return fetch


@pytest.mark.parametrize(
    'exception, status, counts_as_failure',
    [
        (SourceDown('HTTP 503'), 'down', True),
        (SourceBlocked('HTTP 403 Cloudflare challenge'), 'blocked', True),
        (ParseError('unexpected shape'), 'failing', True),
        (KeyError('title'), 'failing', True),
        (SourceDisabled('KEY not set'), 'disabled', False),
    ],
)
def test_status_of_exceptions(db, exception, status, counts_as_failure):
    adapter = make_adapter(fetch=raises(exception))
    assert run(db, adapter) == status
    row = source_row(db)
    assert row.status == status
    assert row.status_detail
    assert row.last_run_at == NOW
    assert row.last_success_at is None
    assert row.consecutive_failures == (1 if counts_as_failure else 0)
    assert (row.last_error_at == NOW) == counts_as_failure
    assert outings_of(db) == []


def test_disabled_by_missing_secret(db, monkeypatch):
    monkeypatch.delenv('FAKE_KEY', raising=False)
    adapter = make_adapter(fetch=ok_fetch, secrets=('FAKE_KEY',))
    assert run(db, adapter) == 'disabled'
    assert source_row(db).status_detail == 'FAKE_KEY not set'
    assert outings_of(db) == []

    # the secret comes from the environment
    monkeypatch.setenv('FAKE_KEY', 's3cr3t-value')
    assert run(db, adapter) == 'ok'
    assert adapter.calls[-1].secrets == {'FAKE_KEY': 's3cr3t-value'}


def test_secret_from_a_file(db, monkeypatch, tmp_path):
    monkeypatch.delenv('FAKE_KEY', raising=False)
    secret = tmp_path / 'fake_key'
    secret.write_text('from-file\n')
    monkeypatch.setenv('FAKE_KEY_FILE', str(secret))
    adapter = make_adapter(fetch=ok_fetch, secrets=('FAKE_KEY',))
    assert run(db, adapter) == 'ok'
    assert adapter.calls[-1].secrets == {'FAKE_KEY': 'from-file'}
    # the variable itself wins over the file
    monkeypatch.setenv('FAKE_KEY', 'from-env')
    run(db, adapter)
    assert adapter.calls[-1].secrets == {'FAKE_KEY': 'from-env'}


def test_unreadable_or_empty_secret_file_is_a_missing_secret(db, monkeypatch, tmp_path):
    monkeypatch.delenv('FAKE_KEY', raising=False)
    adapter = make_adapter(fetch=ok_fetch, secrets=('FAKE_KEY',))
    monkeypatch.setenv('FAKE_KEY_FILE', str(tmp_path / 'missing'))
    assert run(db, adapter) == 'disabled'
    empty = tmp_path / 'empty'
    empty.write_text('\n')
    monkeypatch.setenv('FAKE_KEY_FILE', str(empty))
    assert run(db, adapter) == 'disabled'
    assert source_row(db).status_detail == 'FAKE_KEY not set'


def test_skitour_key_file(monkeypatch, tmp_path):
    monkeypatch.delenv('SKITOUR_API_KEY', raising=False)
    secret = tmp_path / 'skitour_api_key'
    secret.write_text('  file-key \n')
    monkeypatch.setenv('SKITOUR_API_KEY_FILE', str(secret))
    assert job._secrets(REGISTRY['skitour'], False) == {'SKITOUR_API_KEY': 'file-key'}


def test_no_secret_in_the_detail(db, monkeypatch):
    monkeypatch.setenv('FAKE_KEY', 's3cr3t-value')
    adapter = make_adapter(
        fetch=raises(SourceBlocked('401 for https://x/?key=s3cr3t-value')),
        secrets=('FAKE_KEY',),
    )
    assert run(db, adapter) == 'blocked'
    detail = source_row(db).status_detail
    assert 's3cr3t-value' not in detail
    assert '***' in detail


def test_no_url_encoded_secret_in_the_detail(db, monkeypatch):
    monkeypatch.setenv('FAKE_KEY', 'a/b c+d')
    adapter = make_adapter(
        fetch=raises(SourceDown('503 for https://x/?key=a%2Fb+c%2Bd&k=a%2Fb%20c%2Bd')),
        secrets=('FAKE_KEY',),
    )
    run(db, adapter)
    assert source_row(db).status_detail == '503 for https://x/?key=***&k=***'


def test_detail_is_truncated(db):
    adapter = make_adapter(fetch=raises(SourceDown('x' * 2000)))
    run(db, adapter)
    assert len(source_row(db).status_detail) == 500


def test_item_errors_under_budget_degrade(db):
    def fetch(ctx):
        # 3 errors: not more than max(3, 10%)
        return FetchResult([outing('1')], item_errors=3, cursor={'c': 1})

    assert run(db, make_adapter(fetch=fetch)) == 'degraded'
    row = source_row(db)
    assert row.status == 'degraded'
    assert '3' in row.status_detail
    assert row.last_success_at == NOW
    assert row.consecutive_failures == 0
    assert row.cursor == {'c': 1}
    assert len(outings_of(db)) == 1


def test_item_errors_ratio_budget(db):
    # 10 errors for 100 items + 10: 10 <= 11
    def fetch(ctx):
        return FetchResult([outing(str(i)) for i in range(100)], item_errors=10)

    assert run(db, make_adapter(fetch=fetch)) == 'degraded'
    assert len(outings_of(db)) == 100


def test_item_errors_over_budget_fail_and_upsert_nothing(db):
    def fetch(ctx):
        return FetchResult([outing('1')], item_errors=4, cursor={'c': 9})

    assert run(db, make_adapter(fetch=fetch)) == 'failing'
    row = source_row(db)
    assert row.status == 'failing'
    assert row.last_success_at is None
    assert row.consecutive_failures == 1
    assert row.last_upserted == 0
    assert row.cursor is None
    assert outings_of(db) == []


def test_item_errors_over_the_ratio_fail(db):
    def fetch(ctx):
        return FetchResult([outing(str(i)) for i in range(20)], item_errors=4)

    # 4 > max(3, 2.4)
    assert run(db, make_adapter(fetch=fetch)) == 'failing'
    assert outings_of(db) == []


def test_recovery_resets_failures(db):
    down = make_adapter(fetch=raises(SourceDown('503')))
    run(db, down)
    run(db, down, now=NOW + datetime.timedelta(hours=1))
    assert source_row(db).consecutive_failures == 2
    assert run(db, make_adapter(fetch=ok_fetch), now=NOW + datetime.timedelta(hours=2))
    row = source_row(db)
    assert row.status == 'ok'
    assert row.consecutive_failures == 0
    assert row.last_error_at == NOW + datetime.timedelta(hours=1)
    assert row.status_detail is None


def test_skipped_counters_and_too_old(db):
    old = TODAY - datetime.timedelta(days=40)

    def fetch(ctx):
        return FetchResult(
            [outing('1'), outing('old', date=old)],
            skipped=Counter({'unmapped_activity:climb': 4, 'parse_error': 1}),
        )

    assert run(db, make_adapter(fetch=fetch)) == 'ok'
    row = source_row(db)
    assert row.last_skipped == {
        'unmapped_activity:climb': 4,
        'parse_error': 1,
        'too_old': 1,
    }
    assert row.last_fetched == 2
    assert row.last_upserted == 1
    assert [o.external_id for o in outings_of(db)] == ['1']


def test_areas_are_assigned_by_the_run(db, areas):
    lon, lat = areas['in_both']

    def fetch(ctx):
        return FetchResult([outing('1', lon=lon, lat=lat), outing('2')])

    run(db, make_adapter(fetch=fetch))
    rows = {o.external_id: o for o in outings_of(db)}
    assert rows['1'].area_ids == sorted([areas['big'], areas['small']])
    assert rows['2'].area_ids == []


def test_second_fetch_of_the_same_item_updates_it(db):
    versions = iter(['First', 'Second'])

    def fetch(ctx):
        return FetchResult([outing('1', title=next(versions))])

    adapter = make_adapter(fetch=fetch)
    run(db, adapter)
    first_seen = outings_of(db)[0].first_seen_at
    run(db, adapter, now=NOW + datetime.timedelta(minutes=15))
    rows = outings_of(db)
    assert len(rows) == 1
    assert rows[0].title == 'Second'
    assert rows[0].first_seen_at == first_seen
    assert rows[0].fetched_at == NOW + datetime.timedelta(minutes=15)


def test_storing_error_fails_the_source_not_the_job(db):
    # a title too long for the column: the database refuses the batch
    def fetch(ctx):
        return FetchResult([outing('1', title='x' * 400)], cursor={'c': 1})

    assert run(db, make_adapter(fetch=fetch)) == 'failing'
    row = source_row(db)
    assert row.status == 'failing'
    assert row.cursor is None
    assert outings_of(db) == []


# ------------------------------------------------- the harvester, the policy


def test_a_harvester_per_adapter(fake_registry):
    fake_registry(make_adapter('fake'))
    harvesters = {h.name: h for h in job.partner_harvesters(SETTINGS)}
    assert {'partners.skitour', 'partners.gulliver', 'partners.fake'} <= set(harvesters)
    fake = harvesters['partners.fake']
    assert fake.sources() == ['outings']
    assert fake.source_id('outings') == 'partners.fake:outings'
    assert fake.host('outings') == 'fake.example'
    # and the runner knows them, with the avalanche ones
    from c2corg_api.harvest import runner

    names = [h.name for h in runner.harvesters()]
    assert 'avalanche.caaml' in names
    assert 'partners.fake' in names


def test_the_policy_follows_the_interval():
    from c2corg_api.harvest.policy import next_run

    harvester = job.partner_harvesters({'partners.interval_minutes': '20'})[0]
    policy = harvester.policy
    assert next_run(policy, NOW) == NOW + datetime.timedelta(minutes=20)
    # the backoff starts at the interval, doubled up to 16 times it
    assert next_run(policy, NOW, error_count=3) == NOW + datetime.timedelta(minutes=80)
    assert next_run(policy, NOW, error_count=50) == NOW + datetime.timedelta(
        minutes=320
    )


def test_fetch_runs_the_source_and_returns_a_summary(db, db_connection, fake_registry):
    from c2corg_api.harvest.harvester import State

    fake_registry(make_adapter(fetch=ok_fetch))
    harvester = job.PartnerHarvester(REGISTRY['fake'], SETTINGS, clock=lambda: NOW)
    payload = harvester.fetch('outings', State())
    assert json.loads(payload.content) == {
        'status': 'ok',
        'status_detail': None,
        'fetched': 2,
        'upserted': 2,
        'skipped': {},
    }
    assert payload.content_type == 'application/json'
    assert source_row(db).status == 'ok'
    assert harvester.store(db, 'outings', payload).published


@pytest.mark.parametrize(
    'exception, status',
    [(SourceDown('HTTP 503'), 'down'), (SourceBlocked('HTTP 403'), 'blocked')],
)
def test_a_failed_run_is_an_error_of_the_harvest_source(
    db, db_connection, fake_registry, exception, status
):
    from c2corg_api.harvest.harvester import State

    fake_registry(make_adapter(fetch=raises(exception)))
    harvester = job.PartnerHarvester(REGISTRY['fake'], SETTINGS, clock=lambda: NOW)
    with pytest.raises(job.PartnerRunFailed, match=f'^{status}: {exception}$'):
        harvester.fetch('outings', State())
    assert source_row(db).status == status


def test_disabled_is_not_an_error(db, db_connection, fake_registry, monkeypatch):
    from c2corg_api.harvest.harvester import State

    monkeypatch.delenv('FAKE_KEY', raising=False)
    fake_registry(make_adapter(fetch=ok_fetch, secrets=('FAKE_KEY',)))
    harvester = job.PartnerHarvester(REGISTRY['fake'], SETTINGS, clock=lambda: NOW)
    summary = json.loads(harvester.fetch('outings', State()).content)
    assert summary['status'] == 'disabled'
    assert summary['status_detail'] == 'FAKE_KEY not set'


def test_the_harvest_records_and_backs_off(db, db_connection, fake_registry):
    from c2corg_api.models.harvest import HarvestSource

    fake_registry(make_adapter(fetch=raises(SourceDown('HTTP 503'))))
    job.harvest_partner_outings(only('fake'), now=NOW)
    db.expire_all()
    row = db.get(HarvestSource, 'partners.fake:outings')
    assert row.harvester == 'partners.fake'
    assert row.error_count == 1
    assert row.last_error == "PartnerRunFailed('down: HTTP 503')"
    assert source_row(db).status == 'down'


# -------------------------------------------------------------------- since


def test_since_first_run_and_clamp(db):
    adapter = make_adapter(fetch=ok_fetch)
    run(db, adapter)
    # never run: 14 days back, minus the 2 days of overlap
    assert adapter.calls[0].since == TODAY - datetime.timedelta(days=16)
    assert adapter.calls[0].cursor is None
    assert adapter.calls[0].now == NOW

    # last success 3 hours ago: overlap of 2 days
    later = NOW + datetime.timedelta(hours=3)
    run(db, adapter, now=later)
    assert adapter.calls[1].since == TODAY - datetime.timedelta(days=2)
    assert adapter.calls[1].cursor == {'page': 2}

    # a long outage: clamped to the retention
    much_later = NOW + datetime.timedelta(days=60)
    run(db, adapter, now=much_later)
    assert adapter.calls[2].since == much_later.date() - datetime.timedelta(days=31)


def test_since_without_retention_and_old_outings_stored(db):
    """No retention: a long outage is caught up from the last success."""
    settings = {**SETTINGS, 'partners.retention_days': ''}
    old = outing('old', date=TODAY - datetime.timedelta(days=90))
    adapter = make_adapter(fetch=lambda ctx: FetchResult(outings=[old]))
    run(db, adapter, settings=settings)
    much_later = NOW + datetime.timedelta(days=60)
    run(db, adapter, now=much_later, settings=settings)
    assert adapter.calls[1].since == TODAY - datetime.timedelta(days=2)
    # never dropped as too old
    assert [o.external_id for o in outings_of(db)] == ['old']


def test_since_uses_the_last_success_not_the_last_run(db):
    adapter = make_adapter(fetch=ok_fetch)
    run(db, adapter)
    fail = make_adapter(fetch=raises(SourceDown('503')))
    run(db, fail, now=NOW + datetime.timedelta(days=5))
    run(db, adapter, now=NOW + datetime.timedelta(days=6))
    # the success of day 0, not the failure of day 5
    assert adapter.calls[1].since == TODAY - datetime.timedelta(days=2)


# ------------------------------------------------------------------ cursors


def test_cursor_rules(db):
    results = iter(
        [
            FetchResult([outing('1')], cursor={'n': 1}),
            # returning the previous cursor keeps it
            None,
            # None clears it
            FetchResult([outing('3')], cursor=None),
        ]
    )
    seen = []

    def fetch(ctx):
        seen.append(ctx.cursor)
        result = next(results)
        if result is None:
            return FetchResult([outing('2')], cursor=dict(ctx.cursor))
        return result

    adapter = make_adapter(fetch=fetch)
    step = datetime.timedelta(minutes=15)
    run(db, adapter, now=NOW)
    assert source_row(db).cursor == {'n': 1}
    run(db, adapter, now=NOW + step)
    assert source_row(db).cursor == {'n': 1}
    run(db, adapter, now=NOW + 2 * step)
    assert source_row(db).cursor is None
    assert seen == [None, {'n': 1}, {'n': 1}]


def test_a_failed_run_keeps_the_cursor(db):
    run(db, make_adapter(fetch=ok_fetch))
    assert source_row(db).cursor == {'page': 2}
    step = datetime.timedelta(minutes=15)
    run(db, make_adapter(fetch=raises(SourceDown('503'))), now=NOW + step)
    assert source_row(db).cursor == {'page': 2}

    def too_many_errors(ctx):
        return FetchResult([], item_errors=10, cursor={'page': 99})

    run(db, make_adapter(fetch=too_many_errors), now=NOW + 2 * step)
    row = source_row(db)
    assert row.status == 'failing'
    assert row.cursor == {'page': 2}


# ------------------------------------------------------------- fixture mode


@pytest.fixture
def fixtures_dir(tmp_path):
    directory = tmp_path / 'fake'
    directory.mkdir()
    (directory / 'manifest.json').write_text(
        json.dumps(
            {
                'source': 'fake',
                'recorded_at': '2026-11-10',
                'synthetic': True,
                'entries': [],
            }
        )
    )
    return tmp_path


def fixture_transport(fixtures_dir, adapter):
    return FixtureTransport(fixtures_dir, 'fake', rate=type(adapter).rate)


def test_fixture_mode_shifts_the_dates(db, fixtures_dir, caplog):
    def fetch(ctx):
        # the recording day, 3 days before it, and a day that is too old once
        # shifted (51 days before the recording: 65 days before today)
        return FetchResult(
            [
                outing('rec', date=datetime.date(2026, 11, 10)),
                outing('three', date=datetime.date(2026, 11, 7)),
                outing('old', date=datetime.date(2026, 9, 20)),
            ]
        )

    adapter = make_adapter(fetch=fetch, secrets=('FAKE_KEY', 'OTHER'))
    with caplog.at_level('WARNING'):
        status = run(db, adapter, transport=fixture_transport(fixtures_dir, adapter))
    assert status == 'ok'
    rows = {o.external_id: o for o in outings_of(db)}
    # 14 days of shift: today - recorded_at
    assert rows['rec'].date == TODAY
    assert rows['three'].date == TODAY - datetime.timedelta(days=3)
    assert 'old' not in rows
    assert source_row(db).last_skipped == {'too_old': 1}
    assert len([r for r in caplog.records if 'shifted' in r.getMessage()]) == 1
    # no secret needed in fixture mode
    assert adapter.calls[0].secrets == {'FAKE_KEY': 'fixture', 'OTHER': 'fixture'}


def test_fixture_mode_shift_follows_the_clock(db, fixtures_dir):
    adapter = make_adapter(
        fetch=lambda ctx: FetchResult([outing('rec', date=datetime.date(2026, 11, 10))])
    )
    transport = fixture_transport(fixtures_dir, adapter)
    run(db, adapter, now=NOW + datetime.timedelta(days=2), transport=transport)
    assert outings_of(db)[0].date == TODAY + datetime.timedelta(days=2)


def test_fixture_mode_gives_the_adapter_the_recording_clock(db, fixtures_dir):
    # weeks after the recording, the adapter still sees the recorded items as
    # recent: its `since` filter must not drop them
    later = NOW + datetime.timedelta(days=40)
    adapter = make_adapter(
        fetch=lambda ctx: FetchResult([outing('rec', date=datetime.date(2026, 11, 9))])
    )
    transport = fixture_transport(fixtures_dir, adapter)
    run(db, adapter, now=later, transport=transport)
    ctx = adapter.calls[0]
    # recorded on 2026-11-10: the first run reads 16 days before it
    assert ctx.now == datetime.datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
    assert ctx.since == datetime.date(2026, 10, 25)
    assert outings_of(db)[0].date == later.date() - datetime.timedelta(days=1)


def test_synthetic_fixtures_are_refused_unless_allowed(db, fixtures_dir, caplog):
    adapter = make_adapter(fetch=ok_fetch)
    settings = {**SETTINGS, 'partners.allow_synthetic': 'false'}
    transport = fixture_transport(fixtures_dir, adapter)
    assert transport.synthetic
    with caplog.at_level('ERROR'):
        status = run(db, adapter, settings=settings, transport=transport)
    assert status == 'failing'
    row = source_row(db)
    assert 'synthetic' in row.status_detail
    assert 'partners.allow_synthetic' in row.status_detail
    assert row.consecutive_failures == 1
    assert adapter.calls == []
    assert outings_of(db) == []
    assert [r for r in caplog.records if r.levelname == 'ERROR']
    # the setting missing altogether is a refusal too
    settings.pop('partners.allow_synthetic')
    assert run(db, adapter, settings=settings, transport=transport) == 'failing'
    # allowed (dev): runs
    assert run(db, adapter, transport=transport) == 'ok'


def test_recorded_fixtures_need_no_permission(db, fixtures_dir):
    path = fixtures_dir / 'fake' / 'manifest.json'
    manifest = json.loads(path.read_text())
    path.write_text(json.dumps({**manifest, 'synthetic': False}))
    adapter = make_adapter(fetch=ok_fetch)
    settings = {**SETTINGS, 'partners.allow_synthetic': 'false'}
    transport = fixture_transport(fixtures_dir, adapter)
    assert run(db, adapter, settings=settings, transport=transport) == 'ok'


def test_http_mode_never_shifts_the_dates(db):
    date = TODAY - datetime.timedelta(days=3)
    adapter = make_adapter(fetch=lambda ctx: FetchResult([outing('1', date=date)]))
    run(db, adapter)
    assert outings_of(db)[0].date == date


def test_fixture_mode_end_to_end(db, db_connection, fixtures_dir, fake_registry):
    adapter = make_adapter(
        fetch=lambda ctx: FetchResult(
            [outing('rec', date=datetime.date(2026, 11, 10))], cursor={'a': 1}
        )
    )
    fake_registry(adapter)
    settings = {
        **SETTINGS,
        **only('fake'),
        'partners.transport': 'fixtures',
        'partners.fixtures_dir': str(fixtures_dir),
    }
    job.harvest_partner_outings(settings, now=NOW)
    assert outings_of(db)[0].date == TODAY
    assert source_row(db).status == 'ok'


@pytest.mark.parametrize('days_after', [0, 40])
def test_fixture_mode_with_the_real_adapters(db, db_connection, days_after):
    # the local demo: the recorded fixtures of every source, even weeks later
    settings = {
        **SETTINGS,
        **only('skitour', 'gulliver'),
        'partners.transport': 'fixtures',
    }
    now = NOW + datetime.timedelta(days=days_after)
    job.harvest_partner_outings(settings, now=now)
    for name in ('skitour', 'gulliver'):
        assert source_row(db, name).status in ('ok', 'degraded')
        rows = outings_of(db, name)
        assert rows
        assert max(r.date for r in rows) <= now.date()
        assert max(r.date for r in rows) >= now.date() - datetime.timedelta(days=2)


@pytest.mark.parametrize(
    'directory, message',
    [
        ('skitour_no_key', 'NO API KEY'),
        ('skitour_bad_key', 'INVALID API KEY'),
    ],
)
def test_skitour_key_error_is_blocked(db, directory, message):
    # skitour answers HTTP 200 + {"ERROR": ...} when it rejects the key
    fixtures = Path(__file__).parents[1] / 'partners' / 'fixtures'
    adapter = REGISTRY['skitour']()
    transport = FixtureTransport(fixtures, directory, rate=adapter.rate)
    settings = {**SETTINGS, **only('skitour')}
    run(db, adapter, transport=transport, settings=settings)
    row = source_row(db, 'skitour')
    assert row.status == 'blocked'
    assert row.status_detail == f'skitour API error: {message}'
    assert row.consecutive_failures == 1
    assert not outings_of(db, 'skitour')


# ------------------------------------------------------------ the whole job


def test_one_failing_source_does_not_stop_the_others(
    db, db_connection, fake_registry, monkeypatch
):
    monkeypatch.delenv('FAKE_KEY', raising=False)
    boom = make_adapter('boom', fetch=raises(SourceDown('503')))
    blocked = make_adapter('blocked', fetch=raises(SourceBlocked('403')))
    crash = make_adapter('crash', fetch=raises(RuntimeError('bug')))
    disabled = make_adapter('disabled', fetch=ok_fetch, secrets=('FAKE_KEY',))
    good = make_adapter(
        'good', fetch=lambda ctx: FetchResult([outing('7', source='good')])
    )
    fake_registry(boom, blocked, crash, disabled, good)
    settings = {**SETTINGS, **only('boom', 'blocked', 'crash', 'disabled', 'good')}

    job.harvest_partner_outings(settings, now=NOW)

    statuses = {
        name: source_row(db, name).status
        for name in ('boom', 'blocked', 'crash', 'disabled', 'good')
    }
    assert statuses == {
        'boom': 'down',
        'blocked': 'blocked',
        'crash': 'failing',
        'disabled': 'disabled',
        'good': 'ok',
    }
    assert [o.external_id for o in outings_of(db, 'good')] == ['7']
    # nothing was lost: the next run goes on
    job.harvest_partner_outings(settings, now=NOW + datetime.timedelta(hours=1))
    assert source_row(db, 'good').last_run_at == NOW + datetime.timedelta(hours=1)


def test_harvest_records_a_source_that_cannot_start(
    db, db_connection, fake_registry, fixtures_dir, tmp_path
):
    # fixtures requested but the manifest of the source is missing
    fake_registry(make_adapter('nofixture', fetch=ok_fetch))
    settings = {
        **SETTINGS,
        **only('nofixture'),
        'partners.transport': 'fixtures',
        'partners.fixtures_dir': str(tmp_path),
    }
    job.harvest_partner_outings(settings, now=NOW)
    row = source_row(db, 'nofixture')
    assert row.status == 'failing'
    assert 'manifest.json' in row.status_detail
    assert row.consecutive_failures == 1


def test_record_failure_masks_the_secrets(
    db, db_connection, fake_registry, monkeypatch
):
    monkeypatch.setenv('FAKE_KEY', 's3cr3t-value')
    fake_registry(make_adapter('fake', fetch=ok_fetch, secrets=('FAKE_KEY',)))

    def broken(adapter_cls, settings):
        raise RuntimeError('cannot reach https://x/?key=s3cr3t-value&k=s3cr3t%2Dvalue')

    monkeypatch.setattr(job, 'transport_for', broken)
    job.harvest_partner_outings({**SETTINGS, **only('fake')}, now=NOW)
    row = source_row(db)
    assert row.status == 'failing'
    assert 's3cr3t-value' not in row.status_detail
    assert row.status_detail.startswith('RuntimeError: cannot reach https://x/?key=***')


def test_record_failure_truncates(db):
    job._record_failure(db, 'fake', NOW, ValueError('x' * 2000))
    assert len(source_row(db).status_detail) == 500


def test_sources_missing_from_the_configuration_are_disabled(
    db, db_connection, fake_registry
):
    fake_registry(make_adapter('fake', fetch=ok_fetch))
    fake_registry(make_adapter('other', fetch=ok_fetch))
    both = {**SETTINGS, **only('fake', 'other')}
    job.harvest_partner_outings(both, now=NOW)
    assert source_row(db, 'other').status == 'ok'
    # `other` is dropped from the configuration; skitour and gulliver never were
    job.harvest_partner_outings(
        {**SETTINGS, **only('fake')},
        now=NOW + datetime.timedelta(hours=1),
    )
    assert source_row(db, 'fake').status == 'ok'
    for name in ('other', 'skitour', 'gulliver'):
        row = source_row(db, name)
        assert (row.status, row.status_detail) == ('disabled', 'not configured')
        assert row.consecutive_failures == 0
    # configured again: it runs
    job.harvest_partner_outings(both, now=NOW + datetime.timedelta(hours=2))
    row = source_row(db, 'other')
    assert (row.status, row.status_detail) == ('ok', None)


def test_harvest_uses_the_lookup_cache(db, db_connection, fake_registry):
    def fetch(ctx):
        if ctx.lookups.get('route:1') is None:
            ctx.lookups.put('route:1', {'name': 'Col'})
        return FetchResult([outing('1', source='fake')])

    fake_registry(make_adapter('fake', fetch=fetch))
    job.harvest_partner_outings({**SETTINGS, **only('fake')}, now=NOW)
    db.expire_all()
    assert db.get(PartnerLookup, ('fake', 'route:1')).data == {'name': 'Col'}


def test_lookups_survive_a_down_source(db):
    def fetch(ctx):
        ctx.lookups.put('route:1', {'name': 'Col'})
        raise SourceDown('503')

    run(db, make_adapter(fetch=fetch), lookups=job.DbLookupCache(db, 'fake'))
    assert db.get(PartnerLookup, ('fake', 'route:1')).data == {'name': 'Col'}


# ---------------------------------------------------------------- scheduler


def scheduled_jobs(settings):
    with (
        patch.object(jobs, 'BackgroundScheduler') as scheduler_class,
        patch.object(jobs.atexit, 'register'),
    ):
        jobs.configure_scheduler_from_config(settings)
    return {
        call.kwargs['id']: call.kwargs
        for call in scheduler_class.return_value.add_job.call_args_list
    }


def test_scheduler_adds_the_harvest_only_when_enabled():
    added = scheduled_jobs({'harvest.partners.enabled': 'false'})
    assert 'harvest_tick' not in added
    assert 'harvest_partner_outings' not in added
    assert 'purge_token' in added


def test_scheduler_always_purges_and_marks_the_partner_rows():
    # the licence: rows must not outlive the retention, harvest on or off
    for settings in ({'harvest.partners.enabled': 'false'}, {}):
        added = scheduled_jobs(settings)
        purge = added['purge_partner_outings']
        assert (purge['trigger'], purge['hour'], purge['minute']) == ('cron', 1, 40)
        assert purge['kwargs'] == {'settings': settings}
        mark = added['mark_unconfigured_partner_sources']
        assert mark['trigger'] == 'date'
        assert mark['kwargs'] == {'settings': settings}


def test_scheduler_harvests_the_partners_with_the_tick():
    # one wiring for all the harvesters: the harvest tick of c2corg_api.harvest
    settings = {'harvest.partners.enabled': 'true'}
    added = scheduled_jobs(settings)
    assert 'harvest_partner_outings' not in added
    tick = added['harvest_tick']
    assert tick['kwargs'] == {'settings': settings}
    from c2corg_api.harvest import runner

    names = [h.name for h in runner.enabled_harvesters(settings)]
    assert 'partners.skitour' in names
    assert 'avalanche.caaml' not in names


def run_script(settings, argv, tmp_path=None):
    from c2corg_api.scripts.jobs import harvest_partners

    with (
        patch.object(harvest_partners, 'setup_logging'),
        patch.object(harvest_partners, 'get_appsettings', return_value=settings),
        patch.object(harvest_partners, 'engine_from_config'),
        patch.object(harvest_partners.DBSession, 'configure'),
        patch.object(harvest_partners, 'harvest_partner_outings') as harvest,
    ):
        harvest_partners.main(argv)
    return harvest


def test_harvest_script_runs_the_job_once():
    settings = {'harvest.partners.enabled': 'true'}
    harvest = run_script(settings, ['x', 'development.ini'])
    harvest.assert_called_once_with(settings)
    with pytest.raises(SystemExit):
        run_script(settings, ['x'])


@pytest.mark.parametrize('enabled', ['false', '', None])
def test_harvest_script_refuses_when_disabled(enabled, capsys):
    settings = {} if enabled is None else {'harvest.partners.enabled': enabled}
    from c2corg_api.scripts.jobs import harvest_partners

    with (
        patch.object(harvest_partners, 'setup_logging'),
        patch.object(harvest_partners, 'get_appsettings', return_value=settings),
        patch.object(harvest_partners, 'engine_from_config') as engine,
        patch.object(harvest_partners, 'harvest_partner_outings') as harvest,
        pytest.raises(SystemExit) as exit_info,
    ):
        harvest_partners.main(['x', 'development.ini'])
    assert exit_info.value.code == 1
    harvest.assert_not_called()
    engine.assert_not_called()
    err = capsys.readouterr().err
    assert 'harvest.partners.enabled is not true' in err
    assert '--force' in err


def test_harvest_script_force_runs_anyway():
    settings = {'harvest.partners.enabled': 'false'}
    harvest = run_script(settings, ['x', 'development.ini', '--force'])
    harvest.assert_called_once_with({'harvest.partners.enabled': 'true'})


# ------------------------------------------------------------------ routes


def stored_routes(db, external_id='1', source='fake'):
    db.expire_all()
    return db.scalar(
        select(PartnerOuting.routes).where(
            PartnerOuting.source == source, PartnerOuting.external_id == external_id
        )
    )


def test_the_routes_are_stored_with_the_outing(db):
    route = HarvestedRoute(external_id='12', title='Summit, North', url='https://x/12')
    job.upsert_outings(db, [outing('1', routes=(route,))], NOW)
    # the fake source cannot build the page of a route: the link is stored too
    assert stored_routes(db) == [
        {'id': '12', 'title': 'Summit, North', 'url': 'https://x/12'}
    ]


def test_the_link_of_a_route_is_stored_only_where_the_source_cannot_build_it(db):
    link = 'https://elsewhere.example/page'
    routes = (HarvestedRoute(external_id='12', title='Topo', url=link),)
    job.upsert_outings(
        db,
        [
            outing('1', source='skitour', routes=routes),
            outing('2', source='gulliver', routes=routes),
        ],
        NOW,
    )
    # skitour builds `https://skitour.fr/topos/12` from the id: nothing stored
    assert stored_routes(db, '1', 'skitour') == [{'id': '12', 'title': 'Topo'}]
    assert stored_routes(db, '2', 'gulliver') == [
        {'id': '12', 'title': 'Topo', 'url': link}
    ]


def test_one_batch_keeps_and_overwrites_the_routes_row_by_row(db):
    """A multi-row VALUES mixing None (null()) and lists: each row on its own."""
    old = (HarvestedRoute(external_id='12', title='Old'),)
    new = (HarvestedRoute(external_id='13', title='New'),)
    job.upsert_outings(
        db,
        [outing(str(n), routes=old) for n in range(1, 5)] + [outing('5')],
        NOW,
    )
    later = NOW + datetime.timedelta(hours=1)
    job.upsert_outings(
        db,
        [
            outing('1'),  # not read: kept
            outing('2', routes=new),  # replaced
            outing('3', routes=()),  # none: cleared
            outing('4'),  # not read: kept
            outing('5', routes=new),  # never read before: set
            outing('6'),  # new row, never read: NULL
            outing('7', routes=new),  # new row
        ],
        later,
    )
    assert [stored_routes(db, str(n)) for n in range(1, 8)] == [
        [{'id': '12', 'title': 'Old'}],
        [{'id': '13', 'title': 'New'}],
        [],
        [{'id': '12', 'title': 'Old'}],
        [{'id': '13', 'title': 'New'}],
        None,
        [{'id': '13', 'title': 'New'}],
    ]


def test_routes_not_read_keep_the_stored_ones_and_none_read_clears_them(db):
    first = (HarvestedRoute(external_id='12', title='Topo'),)
    job.upsert_outings(db, [outing('1', routes=first)], NOW)
    # a run that did not read the routes (None, the default): the outing is
    # updated, its routes stay
    later = NOW + datetime.timedelta(hours=1)
    job.upsert_outings(db, [outing('1', title='Renamed')], later)
    assert stored_routes(db) == [{'id': '12', 'title': 'Topo'}]
    assert outings_of(db)[0].title == 'Renamed'
    # read, and the outing names another topo: replaced
    other = (HarvestedRoute(external_id='13', title='Other'),)
    job.upsert_outings(db, [outing('1', routes=other)], later)
    assert stored_routes(db) == [{'id': '13', 'title': 'Other'}]
    # read, none any more (the author removed the topo): cleared, not NULL
    job.upsert_outings(db, [outing('1', routes=())], later)
    assert stored_routes(db) == []
    # an outing never read has NULL, not the JSON null
    job.upsert_outings(db, [outing('2')], later)
    assert stored_routes(db, '2') is None
    row = db.execute(
        select(PartnerOuting.id).where(
            PartnerOuting.external_id == '2', PartnerOuting.routes.is_(None)
        )
    ).first()
    assert row is not None
