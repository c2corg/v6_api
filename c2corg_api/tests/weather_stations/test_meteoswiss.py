"""The harvesters of MeteoSwiss, on files cut from the real ones.

data/meteoswiss_smn_*: ABO and DAV (snow and wind), ARO (wind, no snow sensor)
and AIG (381 m); data/meteoswiss_nime_*: ABO, ARO and ABG (647 m). DAV: the
`_t_now` of 26 December 2026 from 00:00 to 02:50, the end of its `_t_recent`
(25 December from 20:00); ARO: the last days of its `_d_recent`.
"""

import csv
import io
import json
from datetime import timedelta
from unittest.mock import patch

import pytest
import requests

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import NotModified, Payload, State
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401
from c2corg_api.tests.weather_stations import providers
from c2corg_api.tests.weather_stations.providers import utc
from c2corg_api.weather_stations import feeds, meteoswiss, store
from c2corg_api.weather_stations.model import Station

NOW = utc(2026, 12, 26, 4)
MIDNIGHT = utc(2026, 12, 26)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    providers.freeze(monkeypatch, NOW)


def text(name):
    return providers.content(f'meteoswiss_{name}.csv').decode('cp1252')


def rows(name):
    return {
        row['reference_timestamp']: row
        for row in csv.DictReader(io.StringIO(text(name)), delimiter=';')
    }


LIST_URLS = {
    meteoswiss.list_url(network, kind): providers.content(
        f'meteoswiss_{network}_{kind}.csv'
    )
    for network in ('smn', 'nime')
    for kind in ('stations', 'datainventory')
}


def fetch_list():
    with patch.object(feeds.requests, 'get', side_effect=providers.answers(LIST_URLS)):
        return meteoswiss.MeteoSwissStationsHarvester().fetch('list', State())


def store_list(session):
    harvester = meteoswiss.MeteoSwissStationsHarvester()
    return harvester.store(session, 'list', fetch_list())


def smn_payload(today=None, recent=None):
    today = text('DAV_t_now') if today is None else today
    recent = text('DAV_t_recent') if recent is None else recent
    return Payload(json.dumps({'now': today, 'recent': recent}).encode())


def store_smn(session, payload=None, code='DAV'):
    harvester = meteoswiss.MeteoSwissSmnHarvester()
    return harvester.store(session, code, payload or smn_payload())


def save_dav(session, code='DAV'):
    store.save_stations(
        session,
        [
            Station(
                provider='meteoswiss',
                code=code,
                name='Davos',
                country='CH',
                lon=9.84,
                lat=46.81,
                elevation=1594,
                attribution='Source: MeteoSwiss',
                license='CC BY 4.0',
            )
        ],
    )


def test_stations(db_session):
    stored = store_list(db_session)
    assert stored.state == {
        'smn': ['ABO', 'ARO', 'DAV'],
        'nime': ['ABO-nime', 'ARO-nime'],
    }
    found = providers.stations(db_session, 'meteoswiss')
    assert set(found) == {'ABO', 'ARO', 'DAV', 'ABO-nime', 'ARO-nime'}
    station = found['ABO']
    assert (station.name, station.country, station.elevation, station.kind) == (
        'Adelboden',
        'CH',
        1321,
        'automatic',
    )
    assert station.license == 'CC BY 4.0'
    assert station.attribution == 'Source: MeteoSwiss'
    assert 'meteoswiss' in station.metadata_url
    assert station.extra['station_canton'] == 'BE'
    assert station.extra['station_dataowner'] == 'MeteoSchweiz, SLF'
    # accents of Windows-1252
    assert station.extra['station_exposition_en'] == 'south-eastern oriented slope'
    assert station.sensors == [
        'humidity',
        'precipitation',
        'snow_depth',
        'temperature',
        'wind',
    ]
    # no snow sensor
    assert 'snow_depth' not in found['ARO'].sensors
    manual = found['ARO-nime']
    assert (manual.kind, manual.sensors, manual.name) == (
        'manual',
        ['snow_depth'],
        'Arosa',
    )


def test_a_list_halved_or_broken(db_session):
    harvester = meteoswiss.MeteoSwissStationsHarvester()
    db_session.add(
        HarvestSource(
            id=harvester.source_id('list'),
            harvester=harvester.name,
            next_run_at=NOW,
            state={'smn': ['x'] * 72, 'nime': []},
        )
    )
    db_session.flush()
    with pytest.raises(ValueError, match='72 before'):
        store_list(db_session)
    with pytest.raises(ValueError, match='no column'):
        meteoswiss.kept_stations('smn', b'<html></html>', b'<html></html>')


def test_one_row_an_hour(db_session):
    save_dav(db_session)
    stored = store_smn(db_session)
    assert stored.state == {'recent': '2026-12-26'}
    found = providers.observations(db_session, 'meteoswiss:DAV')
    # from the tail of yesterday: 20:00 is the first row, 21:00 the first whole
    assert min(found) == utc(2026, 12, 25, 21)
    # and on over midnight, to the last hour ended (02:50 is the last row)
    assert max(found) == utc(2026, 12, 26, 2)
    now, recent = rows('DAV_t_now'), rows('DAV_t_recent')
    at = now['26.12.2026 00:00']
    hour = [recent[f'25.12.2026 23:{m}0'] for m in range(1, 6)] + [at]
    row = found[MIDNIGHT]
    assert row.temperature == pytest.approx(float(at['tre200s0']))
    assert row.humidity == pytest.approx(float(at['ure200s0']))
    # m/s, not the km/h of fu3010z0
    assert row.wind_speed == pytest.approx(float(at['fkl010z0']))
    assert row.wind_direction == int(at['dkl010z0'])
    assert row.snow_depth == float(at['htoauts0'])
    gusts = [float(r['fkl010z1']) for r in hour]
    assert row.wind_gust == pytest.approx(max(gusts))
    temperatures = [float(r['tre200s0']) for r in hour]
    assert row.temperature_min == pytest.approx(min(temperatures))
    assert row.temperature_max == pytest.approx(max(temperatures))
    assert row.precipitation_1h == pytest.approx(
        sum(float(r['rre150z0']) for r in hour)
    )


def test_nothing_lost(db_session):
    save_dav(db_session)
    store_smn(db_session)
    row = providers.observations(db_session, 'meteoswiss:DAV')[MIDNIGHT]
    for name, raw in rows('DAV_t_now')['26.12.2026 00:00'].items():
        if name in (meteoswiss.CODE_FIELD, meteoswiss.TIME_FIELD) or not raw:
            continue
        column = meteoswiss.SMN_COLUMNS.get(name)
        if column is None:
            assert row.extra[name] == feeds.value(raw)
        elif name == 'rre150z0':
            # the sum of the hour
            assert row.precipitation_1h is not None
        elif name == 'fkl010z1':
            assert row.wind_gust >= float(raw) - 1e-6
        else:
            assert getattr(row, column) == pytest.approx(float(raw)), name
    assert 'tre005s0' in row.extra and 'fu3010z0' in row.extra


def test_today_alone(db_session):
    save_dav(db_session)
    stored = store_smn(db_session, smn_payload(recent=''))
    assert stored.state == {}
    found = providers.observations(db_session, 'meteoswiss:DAV')
    # the file starts at 00:00: the hour ending then is not in it
    assert sorted(found) == [utc(2026, 12, 26, 1), utc(2026, 12, 26, 2)]


def test_a_recent_file_behind_is_read_again(db_session):
    save_dav(db_session)
    lines = text('DAV_t_recent').splitlines()
    # ends at 21:50: the day is not over, and does not meet today's file
    behind = '\n'.join(lines[: 1 + 12])
    stored = store_smn(db_session, smn_payload(recent=behind))
    assert stored.state == {}
    found = providers.observations(db_session, 'meteoswiss:DAV')
    assert sorted(found) == [
        utc(2026, 12, 25, 21),
        utc(2026, 12, 26, 1),
        utc(2026, 12, 26, 2),
    ]


def test_a_recent_file_short_of_the_last_reading_is_read_again(db_session):
    save_dav(db_session)
    lines = text('DAV_t_recent').splitlines()
    assert lines[-1].startswith('DAV;25.12.2026 23:50;')
    stored = store_smn(db_session, smn_payload(recent='\n'.join(lines[:-1])))
    assert stored.state == {}


def test_another_station(db_session):
    save_dav(db_session, 'ABO')
    with pytest.raises(ValueError, match='not the file of this station'):
        store_smn(db_session, code='ABO')


def recent_get(url, headers, **kwargs):
    content = providers.content('meteoswiss_DAV_t_recent.csv')
    if url.endswith('_t_now.csv'):
        if headers.get('If-None-Match') == '"now"':
            return providers.response(status=304)
        return providers.response(
            providers.content('meteoswiss_DAV_t_now.csv'), ETag='"now"'
        )
    start, _, end = headers['Range'].removeprefix('bytes=').partition('-')
    if start:
        return providers.response(content[: int(end) + 1], status=206)
    # the end, from the middle of a line
    return providers.response(content[-int(end) :], status=206)


def test_fetch_the_recent_file_once_a_day(monkeypatch):
    harvester = meteoswiss.MeteoSwissSmnHarvester()
    monkeypatch.setattr(meteoswiss, 'RECENT_BYTES', 500)
    state = State(etag='"now"', data={})
    with patch.object(feeds.requests, 'get', side_effect=recent_get) as get:
        # at the first run of a station: not conditional, else a 304 ends there
        fetched = harvester.fetch('DAV', state)
    assert [c.args[0].rsplit('_dav_')[1] for c in get.call_args_list] == [
        't_now.csv',
        't_recent.csv',
        't_recent.csv',
    ]
    assert fetched.etag == '"now"'
    recent = json.loads(fetched.content)['recent'].splitlines()
    # the header and whole lines
    assert recent[0].startswith('station_abbr;')
    assert len(recent) > 1
    assert all(line.startswith('DAV;') and line.count(';') > 30 for line in recent[1:])

    for data, when in (
        # read today
        ({'recent': '2026-12-26'}, NOW),
        # read yesterday, and not yet written again
        ({'recent': '2026-12-25'}, utc(2026, 12, 26, 3)),
    ):
        monkeypatch.setattr(feeds, 'now', lambda when=when: when)
        with patch.object(feeds.requests, 'get', side_effect=recent_get) as get:
            with pytest.raises(NotModified):
                harvester.fetch('DAV', State(etag='"now"', data=data))
        assert get.call_count == 1
    monkeypatch.setattr(feeds, 'now', lambda: NOW)
    with patch.object(feeds.requests, 'get', side_effect=recent_get) as get:
        harvester.fetch('DAV', State(etag='"now"', data={'recent': '2026-12-25'}))
    assert get.call_count == 3


def test_days_of_a_manual_station(db_session):
    store_list(db_session)
    harvester = meteoswiss.MeteoSwissNimeHarvester()
    content = providers.content('meteoswiss_ARO_d_recent.csv')
    stored = harvester.store(db_session, 'ARO-nime', Payload(content))
    assert stored.published
    found = providers.observations(db_session, 'meteoswiss:ARO-nime')
    # D 06 UTC: the depth of D, and what fell from D-1 06 to D 06
    row = found[utc(2026, 12, 25, 6)]
    assert (row.snow_depth, row.new_snow, row.new_snow_hours) == (77, 27, 24)
    assert row.extra == {'rre150d0': 27}
    row = found[utc(2026, 12, 24, 6)]
    assert (row.snow_depth, row.new_snow, row.new_snow_hours) == (57, 1, 24)
    # the first day of the file: nothing before it
    assert found[utc(2026, 12, 18, 6)].new_snow is None
    # nothing of the 25th measured yet after 06:00 the next day
    assert max(found) == utc(2026, 12, 25, 6)


NIME_HEADER = 'station_abbr;reference_timestamp;rre150d0;hns000d0;hto000d0\n'


def store_nime(session, *lines):
    content = NIME_HEADER + ''.join(f'ARO;{line}\n' for line in lines)
    meteoswiss.MeteoSwissNimeHarvester().store(
        session, 'ARO-nime', Payload(content.encode())
    )
    return providers.observations(session, 'meteoswiss:ARO-nime')


# the line of 1 January with and without what fell that day
@pytest.mark.parametrize('line', ['01.01.2027 00:00;4;3;41', '01.01.2027 00:00;;;41'])
def test_nime_new_year_keeps_what_fell_on_new_years_eve(db_session, monkeypatch, line):
    """The file holds the current year: from 2 January, not 31 December."""
    store_list(db_session)
    providers.freeze(monkeypatch, utc(2027, 1, 1, 8))
    found = store_nime(db_session, '31.12.2026 00:00;12.5;9;40')
    eve = utc(2027, 1, 1, 6)
    assert (found[eve].new_snow, found[eve].new_snow_hours) == (9, 24)

    providers.freeze(monkeypatch, utc(2027, 1, 2, 8))
    row = store_nime(db_session, line)[eve]
    assert (row.snow_depth, row.new_snow, row.new_snow_hours) == (41, 9, 24)
    assert row.extra == {'rre150d0': 12.5}


def test_nime_first_day_of_a_first_harvest(db_session, monkeypatch):
    store_list(db_session)
    providers.freeze(monkeypatch, utc(2027, 1, 2, 8))
    found = store_nime(db_session, '01.01.2027 00:00;4;3;41')
    row = found[utc(2027, 1, 1, 6)]
    assert (row.snow_depth, row.new_snow) == (41, None)
    assert found[utc(2027, 1, 2, 6)].new_snow == 3


@pytest.mark.parametrize(
    'recent',
    [
        providers.response(status=404),
        providers.response(status=416),
        providers.response(b''),
    ],
)
def test_today_without_the_recent_file(recent):
    """1 January: `_t_recent` missing or empty."""
    today = providers.content('meteoswiss_DAV_t_now.csv')

    def get(url, **kwargs):
        return providers.response(today) if url.endswith('t_now.csv') else recent

    with patch.object(feeds.requests, 'get', side_effect=get):
        fetched = meteoswiss.MeteoSwissSmnHarvester().fetch('DAV', State())
    content = json.loads(fetched.content)
    assert content['recent'] == ''
    assert content['now'] == today.decode('cp1252')


def test_a_recent_file_failing_otherwise():
    today = providers.content('meteoswiss_DAV_t_now.csv')

    def get(url, **kwargs):
        if url.endswith('t_now.csv'):
            return providers.response(today)
        return providers.response(status=500)

    with (
        patch.object(feeds.requests, 'get', side_effect=get),
        pytest.raises(requests.HTTPError),
    ):
        meteoswiss.MeteoSwissSmnHarvester().fetch('DAV', State())


def test_nime_nothing_from_the_future(db_session, monkeypatch):
    store_list(db_session)
    header = 'station_abbr;reference_timestamp;rre150d0;hns000d0;hto000d0\n'
    content = f'{header}ARO;26.12.2026 00:00;;3;40\n'.encode()
    providers.freeze(monkeypatch, utc(2026, 12, 26, 7))
    meteoswiss.MeteoSwissNimeHarvester().store(db_session, 'ARO-nime', Payload(content))
    assert list(providers.observations(db_session, 'meteoswiss:ARO-nime')) == [
        utc(2026, 12, 26, 6)
    ]
    with pytest.raises(ValueError, match='hto000d0'):
        meteoswiss.MeteoSwissNimeHarvester().store(
            db_session, 'ARO-nime', Payload(b'station_abbr;reference_timestamp\n')
        )


def test_harvested_by_the_runner(harvest_session, clock, monkeypatch):  # noqa: F811
    clock.now = utc(2026, 12, 26, 7)
    providers.freeze(monkeypatch, clock.now)
    harvesters = [
        meteoswiss.MeteoSwissStationsHarvester(),
        meteoswiss.MeteoSwissSmnHarvester(
            {'weather_stations.meteoswiss.stations': 'DAV, ARO-nime'}
        ),
        meteoswiss.MeteoSwissNimeHarvester(
            {'weather_stations.meteoswiss.stations': 'DAV, ARO-nime'}
        ),
    ]

    def get(url, headers, **kwargs):
        if url in LIST_URLS:
            return providers.response(LIST_URLS[url])
        if '/dav/' in url:
            return recent_get(url, headers, **kwargs)
        return providers.response(providers.content('meteoswiss_ARO_d_recent.csv'))

    with patch.object(feeds.requests, 'get', side_effect=get):
        runner.harvest_tick(all_harvesters=harvesters, workers=1)
        clock.now += runner.SYNC_EVERY + timedelta(minutes=1)
        providers.freeze(monkeypatch, clock.now)
        runner.harvest_tick(all_harvesters=harvesters, workers=1)
    found = providers.sources(harvest_session)
    assert set(found) == {
        'weather.meteoswiss.stations:list',
        'weather.meteoswiss.smn:DAV',
        'weather.meteoswiss.nime:ARO-nime',
    }
    for source in found.values():
        assert (source.error_count, source.last_error) == (0, None)
    assert found['weather.meteoswiss.smn:DAV'].state == {'recent': '2026-12-26'}
    assert providers.observations(harvest_session, 'meteoswiss:DAV')
    assert providers.observations(harvest_session, 'meteoswiss:ARO-nime')


def test_the_requests():
    smn = meteoswiss.MeteoSwissSmnHarvester()
    assert smn.requests_per_minute == 10
    assert smn.url('DAV') == (
        'https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/dav/ogd-smn_dav_t_now.csv'
    )
    assert (
        meteoswiss.MeteoSwissNimeHarvester()
        .url('ARO-nime')
        .endswith('ogd-nime/aro/ogd-nime_aro_d_recent.csv')
    )


def test_switched_off_by_default():
    providers.check_switched_off(
        'meteoswiss',
        [
            'weather.meteoswiss.stations',
            'weather.meteoswiss.smn',
            'weather.meteoswiss.nime',
        ],
    )
