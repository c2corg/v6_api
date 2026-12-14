"""The second phase of a harvest run: the GPX tracks, and how the API serves them."""

import datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from c2corg_api.jobs import harvest_partner_outings as job
from c2corg_api.jobs import partner_tracks as tracks
from c2corg_api.models.partner_outing import PartnerOuting, PartnerTrack
from c2corg_api.partners.adapter import SourceBlocked, SourceDown
from c2corg_api.partners.model import HarvestedOuting, RateLimit
from c2corg_api.partners.sources.bivouak import BivouakAdapter
from c2corg_api.partners.sources.gulliver import GulliverAdapter
from c2corg_api.partners.sources.skitour import SkitourAdapter
from c2corg_api.partners.transport import FixtureTransport, HttpResponse

UTC = datetime.UTC
NOW = datetime.datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
FIXTURES = Path(__file__).parent.parent / 'partners' / 'fixtures'
GPX = 'https://www.gulliver.it/wp-content/uploads/2026/11/'
MONTECRESTESE = GPX + 'AnelloBorgateMontecrestese.gpx'
VALTOURNENCHE = GPX + '2026-11-22-10-05-42.gpx'
SETTINGS = {
    'partners.transport': 'fixtures',
    'partners.allow_synthetic': 'true',
    'partners.tracks_per_run': '3',
}
LINE = (
    b'<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><trk>'
    b'<trkseg><trkpt lat="45.1" lon="7.1"/><trkpt lat="45.2" lon="7.2"/></trkseg>'
    b'</trk></gpx>'
)


@pytest.fixture
def db(db_connection):
    with Session(db_connection, join_transaction_mode='create_savepoint') as session:
        yield session


def outing(external_id, gpx_url, days_ago=1, author='user1'):
    return HarvestedOuting(
        source='gulliver',
        external_id=external_id,
        url=f'https://www.gulliver.it/itinerari/x/2026/11/26/{external_id}/',
        title=f'Gita {external_id}',
        date=TODAY - datetime.timedelta(days=days_ago),
        activities=('hiking',),
        author=author,
        gpx_url=gpx_url,
    )


class Answers:
    """A transport answering each URL from a dict (a response or an exception)."""

    def __init__(self, answers, budget=3):
        self.answers = answers
        self.rate = RateLimit(10.0, budget, 30)
        self.calls = []

    @property
    def request_count(self):
        return len(self.calls)

    def get(self, url, *, params=None, headers=None):
        self.calls.append(url)
        answer = self.answers.get(url, LINE)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return HttpResponse(answer, {}, b'', url)
        return HttpResponse(200, {}, answer, url)


def stored(db):
    db.expire_all()
    return {t.external_id: t for t in db.scalars(select(PartnerTrack))}


def run(db, transport, now=NOW):
    return tracks.harvest_tracks(db, GulliverAdapter, transport, now, SETTINGS)


def test_settings_and_transport(tmp_path):
    assert tracks.tracks_per_run({}) == 3
    assert tracks.tracks_per_run({'partners.tracks_per_run': '0'}) == 0
    assert tracks._interval({'partners.tracks_interval_seconds': '1'}) == 10.0
    assert tracks._interval({'partners.tracks_interval_seconds': '30'}) == 30.0
    http = tracks.track_transport(GulliverAdapter, {'partners.transport': 'http'})
    assert http.max_bytes == tracks.gpx.MAX_BYTES
    assert http.same_host_redirects
    assert (http.rate.min_interval_s, http.rate.max_requests_per_run) == (10.0, 3)
    # only the sources with a licence for their tracks
    assert tracks.track_transport(BivouakAdapter, SETTINGS, FIXTURES) is None
    assert tracks.has_tracks(SkitourAdapter)
    assert not tracks.has_tracks(BivouakAdapter)
    skitour = tracks.track_transport(SkitourAdapter, SETTINGS, FIXTURES)
    assert isinstance(skitour, FixtureTransport)
    off = {**SETTINGS, 'partners.tracks_per_run': '0'}
    assert tracks.track_transport(GulliverAdapter, off, FIXTURES) is None
    fixtures = tracks.track_transport(GulliverAdapter, SETTINGS, FIXTURES)
    assert isinstance(fixtures, FixtureTransport)
    # the track fixtures are synthetic
    strict = {**SETTINGS, 'partners.allow_synthetic': 'false'}
    assert tracks.track_transport(GulliverAdapter, strict, FIXTURES) is None
    assert tracks.track_transport(GulliverAdapter, SETTINGS, tmp_path) is None


def test_newest_first_within_the_budget(db):
    job.upsert_outings(
        db,
        [
            outing('1', GPX + 'a.gpx', days_ago=5),
            outing('2', GPX + 'b.gpx', days_ago=1),
            outing('3', None),
            outing('4', GPX + 'c.gpx', days_ago=3),
        ],
        NOW,
    )
    transport = Answers({}, budget=2)
    assert run(db, transport) == {'ok': 2, 'failed': 0, 'invalid': 0}
    assert transport.calls == [GPX + 'b.gpx', GPX + 'c.gpx']
    rows = stored(db)
    assert set(rows) == {'2', '4'}
    assert rows['2'].status == 'ok'
    assert rows['2'].point_count == 2
    assert rows['2'].attempts == 1
    # the next run takes the next one, never the same file again
    transport = Answers({}, budget=2)
    run(db, transport, NOW + datetime.timedelta(minutes=15))
    assert transport.calls == [GPX + 'a.gpx']


def test_failures_are_retried_later_then_given_up(db):
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx')], NOW)
    down = Answers({GPX + 'a.gpx': SourceDown('timeout')})
    assert run(db, down)['failed'] == 1
    track = stored(db)['1']
    assert (track.status, track.attempts, track.detail) == ('failed', 1, 'timeout')
    # not before 1 hour, then 2, 4: at most MAX_ATTEMPTS attempts
    now = NOW
    for attempts in range(1, tracks.MAX_ATTEMPTS):
        soon = Answers({GPX + 'a.gpx': SourceDown('timeout')})
        run(db, soon, now + datetime.timedelta(minutes=30))
        assert soon.calls == []
        now += tracks.retry_delay(attempts) + datetime.timedelta(minutes=1)
        later = Answers({GPX + 'a.gpx': SourceDown('timeout')})
        run(db, later, now)
        assert later.calls == [GPX + 'a.gpx']
    assert stored(db)['1'].attempts == tracks.MAX_ATTEMPTS
    never = Answers({})
    run(db, never, now + datetime.timedelta(days=30))
    assert never.calls == []


def test_a_new_file_is_read_again(db):
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx')], NOW)
    run(db, Answers({GPX + 'a.gpx': b'<gpx/>'}))
    assert stored(db)['1'].status == 'invalid'
    assert run(db, Answers({})) == {'ok': 0, 'failed': 0, 'invalid': 0}
    # the report links to another file
    job.upsert_outings(db, [outing('1', GPX + 'b.gpx')], NOW)
    run(db, Answers({}))
    track = stored(db)['1']
    assert (track.status, track.gpx_url, track.attempts) == ('ok', GPX + 'b.gpx', 1)


def has_points(db, external_id):
    db.expire_all()
    return db.scalar(
        select(PartnerTrack.geom.is_not(None)).where(
            PartnerTrack.external_id == external_id
        )
    )


def test_a_removed_link_deletes_the_stored_track_at_the_next_run(db):
    job.upsert_outings(
        db, [outing('1', GPX + 'a.gpx'), outing('2', GPX + 'b.gpx')], NOW
    )
    run(db, Answers({}))
    assert has_points(db, '1') and has_points(db, '2')
    # the report no longer links to a GPX file: the points are not kept
    job.upsert_outings(db, [outing('1', None)], NOW)
    assert has_points(db, '1')  # the outings job does not touch the tracks
    transport = Answers({})
    run(db, transport, NOW + datetime.timedelta(minutes=15))
    assert transport.calls == []
    assert set(stored(db)) == {'2'}  # the others are unaffected
    assert has_points(db, '2')


def test_a_replaced_link_erases_the_old_points_until_the_new_file_is_read(db):
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx')], NOW)
    run(db, Answers({}))
    assert has_points(db, '1')
    job.upsert_outings(db, [outing('1', GPX + 'b.gpx')], NOW)
    # the new file fails: the old file's points must not stay under the new link
    run(db, Answers({GPX + 'b.gpx': SourceDown('timeout')}))
    track = stored(db)['1']
    assert (track.gpx_url, track.status) == (GPX + 'b.gpx', 'failed')
    assert not has_points(db, '1')
    # read at last: replaced
    run(db, Answers({}), NOW + tracks.retry_delay(1) + datetime.timedelta(minutes=1))
    assert stored(db)['1'].status == 'ok'
    assert has_points(db, '1')


def test_the_stale_tracks_go_when_the_phase_is_off(db):
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx')], NOW)
    run(db, Answers({}))
    job.upsert_outings(db, [outing('1', None)], NOW)
    off = {**SETTINGS, 'partners.tracks_per_run': '0'}
    harvester = job.PartnerHarvester(GulliverAdapter, off)
    assert harvester._tracks(db, NOW) is None
    assert stored(db) == {}


def test_a_file_read_ok_is_read_once_more_while_the_outing_is_recent(db):
    """The site may replace the file at the same link: one more read, a day later."""
    job.upsert_outings(
        db,
        [
            outing('1', GPX + 'a.gpx', days_ago=1),
            outing('2', GPX + 'b.gpx', days_ago=30),
        ],
        NOW,
    )
    run(db, Answers({}))
    assert stored(db)['1'].attempts == 1
    # the same day: nothing to do
    same_day = Answers({})
    run(db, same_day, NOW + datetime.timedelta(hours=5))
    assert same_day.calls == []
    # two days later: the recent outing is read again (the new file wins)
    longer = LINE.replace(b'</trkseg>', b'<trkpt lat="45.3" lon="7.3"/></trkseg>')
    again = Answers({GPX + 'a.gpx': longer})
    run(db, again, NOW + datetime.timedelta(days=2))
    assert again.calls == [GPX + 'a.gpx']  # not the 30 days old outing
    assert stored(db)['1'].point_count == 3
    # and never a third time
    never = Answers({})
    run(db, never, NOW + datetime.timedelta(days=4))
    assert never.calls == []


def test_a_link_to_another_host_is_not_a_track(db):
    """The transport does not follow it: the 3xx answer is an invalid file."""
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx')], NOW)
    assert run(db, Answers({GPX + 'a.gpx': 302}))['invalid'] == 1
    assert stored(db)['1'].detail == 'HTTP 302'


@pytest.mark.parametrize(
    ('answer', 'detail'),
    [
        (404, 'HTTP 404'),
        (b'<html>not a gpx</html>', 'not a GPX file'),
        (b'x' * (tracks.gpx.MAX_BYTES + 1), 'too large'),
        (b'<!DOCTYPE gpx [<!ENTITY x SYSTEM "file:///etc/passwd">]><gpx/>', 'refused'),
    ],
)
def test_invalid_files(db, answer, detail):
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx')], NOW)
    assert run(db, Answers({GPX + 'a.gpx': answer}))['invalid'] == 1
    track = stored(db)['1']
    assert track.status == 'invalid'
    assert detail in track.detail
    assert track.geom is None


def test_a_block_stops_the_phase(db):
    job.upsert_outings(
        db, [outing('1', GPX + 'a.gpx', 1), outing('2', GPX + 'b.gpx', 2)], NOW
    )
    transport = Answers({GPX + 'a.gpx': SourceBlocked('HTTP 403')})
    assert run(db, transport) == {'ok': 0, 'failed': 1, 'invalid': 0}
    assert transport.calls == [GPX + 'a.gpx']


def test_a_file_stored_by_another_run_meanwhile_is_skipped(db):
    job.upsert_outings(
        db, [outing('1', GPX + 'a.gpx', 1), outing('2', GPX + 'b.gpx', 2)], NOW
    )

    class Racing(Answers):
        def get(self, url, *, params=None, headers=None):
            if url == GPX + 'a.gpx':
                # a row of the same file appears while it is downloaded
                db.execute(
                    text(
                        'INSERT INTO guidebook.partner_tracks '
                        '(source, external_id, gpx_url, status, attempts) '
                        "VALUES ('gulliver', '1', :url, 'ok', 1)"
                    ),
                    {'url': url},
                )
            return super().get(url, params=params, headers=headers)

    assert run(db, Racing({})) == {'ok': 1, 'failed': 0, 'invalid': 0}
    # the phase went on with the next file
    assert set(stored(db)) == {'2'}


def test_tracks_are_deleted_with_their_outing(db):
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx', days_ago=100)], NOW)
    run(db, Answers({}))
    assert set(stored(db)) == {'1'}
    job.purge_partner_outings(db, NOW, 31)
    db.commit()
    assert stored(db) == {}


def test_the_default_config_never_purges_the_outings_nor_their_tracks(
    db, db_connection
):
    """`partners_retention=""` (env.default): old outings and tracks stay."""
    from c2corg_api.tests.partners.test_defaults import read_env

    env = read_env('env.default')
    settings = {
        'partners.retention_days': env['partners_retention'],
        'partners.lookup_retention_days': env['partners_lookup_retention'],
    }
    job.upsert_outings(db, [outing('1', GPX + 'a.gpx', days_ago=400)], NOW)
    run(db, Answers({}))
    db.commit()
    job.purge_partner_outings_job(settings)
    assert set(stored(db)) == {'1'}
    assert db.scalar(select(func.count()).select_from(PartnerOuting)) == 1


def test_the_harvester_runs_the_phase_after_the_outings(db, db_connection):
    """The demo: the gulliver fixtures, then the synthetic tracks of two reports."""
    settings = {
        'harvest.partners.gulliver.enabled': 'true',
        'partners.transport': 'fixtures',
        'partners.fixtures_dir': '',
        'partners.allow_synthetic': 'true',
        'partners.tracks_per_run': '3',
    }
    job.harvest_partner_outings(settings, now=NOW)
    rows = stored(db)
    # newest first: 3 of the 7 outings with a GPX link of the recording
    assert {k: v.status for k, v in rows.items()} == {
        '350553': 'ok',
        '350592': 'ok',
        '350579': 'ok',
    }
    count = db.scalar(
        select(func.count())
        .select_from(PartnerOuting)
        .where(PartnerOuting.gpx_url.is_not(None))
    )
    assert count == 7


def test_the_harvester_reads_the_skitour_tracks_in_fixture_mode(db, client):
    """skitour.fr: the GPX links of the recording, the synthetic files, the credit."""
    settings = {
        'harvest.partners.skitour.enabled': 'true',
        'partners.transport': 'fixtures',
        'partners.fixtures_dir': '',
        'partners.allow_synthetic': 'true',
        'partners.tracks_per_run': '3',
    }
    job.harvest_partner_outings(settings, now=NOW)
    rows = stored(db)
    # newest first (date, then id): 3 of the 9 outings with a GPX link
    assert {k: v.status for k, v in rows.items()} == {
        '188895': 'ok',
        '188892': 'ok',
        '188887': 'ok',
    }
    assert rows['188892'].point_count == 60
    assert rows['188892'].gpx_url == 'https://skitour.fr/sorties/gpx/188892.gpx'
    linked = db.scalar(
        select(func.count())
        .select_from(PartnerOuting)
        .where(PartnerOuting.source == 'skitour', PartnerOuting.gpx_url.is_not(None))
    )
    assert linked == 9
    db.commit()
    # without the synthetic fixtures allowed, no track phase in fixture mode
    strict = {**settings, 'partners.allow_synthetic': 'false'}
    assert tracks.track_transport(SkitourAdapter, strict, FIXTURES) is None

    feature = client.get('/partner-outings/skitour:188892/track', status=200).json
    props = feature['properties']
    assert (props['source'], props['licence']) == ('skitour', 'CC BY-NC-ND')
    assert props['gpx_url'] == 'https://skitour.fr/sorties/gpx/188892.gpx'
    assert props['url'] == 'https://skitour.fr/sorties/188892'
    assert props['attribution'] == f'© {props["author"]} / skitour.fr — CC BY-NC-ND'
    assert props['author'].startswith('user')  # pseudonymised in the recording
    assert len(feature['geometry']['coordinates'][0]) == 60
    # the fake time, heart rate and author of the synthetic file never come out
    for word in ('Synthetic', '2000-01-01', 'hr', 'ele'):
        assert word not in str(feature)


# -- the API ----------------------------------------------------------------


@pytest.fixture
def with_track(db, monkeypatch):
    monkeypatch.setattr('c2corg_api.views.partner_outings.today', lambda: TODAY)
    job.upsert_outings(
        db,
        [
            outing('1', MONTECRESTESE, author='user7'),
            outing('2', VALTOURNENCHE, author=None),
            outing('3', None),
        ],
        NOW,
    )
    transport = FixtureTransport(FIXTURES, 'gulliver_tracks', RateLimit(10, 3, 30))
    tracks.harvest_tracks(db, GulliverAdapter, transport, NOW, SETTINGS)
    db.commit()


def test_listing_has_track(client, with_track):
    items = client.get('/partner-outings', status=200).json['items']
    by_id = {i['id']: i for i in items}
    assert by_id['gulliver:1']['has_track'] is True
    assert by_id['gulliver:1']['gpx_url'] == MONTECRESTESE
    assert by_id['gulliver:3']['has_track'] is False
    assert by_id['gulliver:3']['gpx_url'] is None


def test_track_feature(client, with_track):
    response = client.get('/partner-outings/gulliver:1/track', status=200)
    assert response.headers['Cache-Control'] == 'public, max-age=3600'
    feature = response.json
    assert feature['type'] == 'Feature'
    assert feature['id'] == 'gulliver:1'
    assert feature['geometry']['type'] == 'MultiLineString'
    (line,) = feature['geometry']['coordinates']
    assert len(line) == 60
    # EPSG:4326, lon lat, 6 decimals: the points of the file
    assert line[0] == [8.325, 46.155]
    assert feature['properties'] == {
        'source': 'gulliver',
        'url': 'https://www.gulliver.it/itinerari/x/2026/11/26/1/',
        'gpx_url': MONTECRESTESE,
        'author': 'user7',
        'attribution': '© user7 / gulliver.it — CC BY-NC-ND',
        'licence': 'CC BY-NC-ND',
        'point_count': 60,
        'simplified': False,
    }
    # nothing of the file but the points
    for word in ('Synthetic', '2000-01-01', 'hr', 'waypoint', 'ele'):
        assert word not in response.text


def test_track_without_author(client, with_track):
    feature = client.get('/partner-outings/gulliver:2/track', status=200).json
    assert feature['properties']['attribution'] == '© gulliver.it — CC BY-NC-ND'


@pytest.mark.parametrize(
    'item_id',
    ['gulliver:3', 'gulliver:404', 'c2c:1', 'nope:1', 'gulliver', 'gulliver:'],
)
def test_no_track(client, with_track, item_id):
    response = client.get(f'/partner-outings/{item_id}/track', status=404)
    assert response.json['status'] == 'error'


def test_a_removed_link_is_no_longer_served(client, db, with_track):
    """The listing dropped the GPX: the old track stays in the table, not served."""
    assert client.get('/partner-outings/gulliver:1/track', status=200)
    job.upsert_outings(db, [outing('1', None, author='user7')], NOW)
    db.commit()
    assert db.scalar(select(func.count()).select_from(PartnerTrack)) == 2  # kept
    items = client.get('/partner-outings', status=200).json['items']
    by_id = {i['id']: i for i in items}
    assert by_id['gulliver:1']['has_track'] is False
    assert by_id['gulliver:1']['gpx_url'] is None
    assert by_id['gulliver:2']['has_track'] is True  # the others are unaffected
    client.get('/partner-outings/gulliver:1/track', status=404)
    client.get('/partner-outings/gulliver:2/track', status=200)


def test_a_replaced_link_serves_nothing_until_the_new_file_is_read(
    client, db, with_track
):
    other = GPX + 'other.gpx'
    job.upsert_outings(db, [outing('1', other, author='user7')], NOW)
    db.commit()
    items = client.get('/partner-outings', status=200).json['items']
    assert {i['id']: i for i in items}['gulliver:1']['has_track'] is False
    client.get('/partner-outings/gulliver:1/track', status=404)
    # the next run reads the new file, and it is served
    run(db, Answers({}))
    db.commit()
    feature = client.get('/partner-outings/gulliver:1/track', status=200).json
    assert feature['properties']['gpx_url'] == other
    assert len(feature['geometry']['coordinates'][0]) == 2
