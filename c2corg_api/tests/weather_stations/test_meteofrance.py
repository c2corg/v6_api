import gzip
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests
from sqlalchemy import func, select

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import NotModified, State
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.models.weather_station import (
    WeatherObservation,
    WeatherObservationDay,
    WeatherStation,
)
from c2corg_api.tests.weather_stations import sample
from c2corg_api.weather_stations import days, meteofrance, store

NOW = datetime(2026, 12, 24, 8, tzinfo=UTC)
NEW_URL = meteofrance.FILE_URL.format(department='06', first=2025, last=2026)
NEXT_URL = meteofrance.FILE_URL.format(department='06', first=2026, last=2027)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    moment = {'now': NOW}
    for module in (meteofrance, store):
        monkeypatch.setattr(module, '_now', lambda: moment['now'])
    return moment


def harvest(session, content, previous=None):
    harvester = meteofrance.MeteoFranceStationsHarvester()
    payload = meteofrance.FilePayload(content, url=NEW_URL, previous=previous or {})
    return harvester.store(session, '06', payload)


def observation(session, station, when):
    session.expire_all()
    return session.get(WeatherObservation, (station, when))


def day(session, station, on):
    session.expire_all()
    return session.get(WeatherObservationDay, (station, on))


def times(session, station):
    return session.scalars(
        select(WeatherObservation.time)
        .where(WeatherObservation.station_id == station)
        .order_by(WeatherObservation.time)
    ).all()


def utc(month, day_of_month, hour=0):
    return datetime(2026, month, day_of_month, hour, tzinfo=UTC)


def test_stations_selected():
    stations, until = meteofrance.scan(sample.file())
    # ANTIBES, at 75 m, is left out
    assert sorted(stations) == ['06073005', '06120401', '06153400', '73040400']
    assert until == utc(12, 21, 12)
    isola = stations['06073005']
    assert (isola.id, isola.name, isola.elevation) == (sample.ISOLA, 'ISOLA 2000', 1912)
    assert (isola.lon, isola.lat) == (7.149, 44.1895)
    assert isola.sensors == ('precipitation', 'snow_depth', 'temperature')
    assert isola.metadata_url.endswith('/fiches/fiche_06073005.pdf')
    assert (isola.attribution, isola.license) == ('Météo-France', 'Licence Ouverte 2.0')
    # the codes do not tell: the rows a day do
    assert {code: s.kind for code, s in stations.items()} == {
        '06073005': 'automatic',
        '06120401': 'manual',
        '06153400': 'automatic',
        '73040400': 'manual',
    }
    assert 'wind' in stations['06153400'].sensors


@pytest.mark.parametrize(
    ('elevation', 'fields', 'kept'),
    [
        ('800', {'NEIGETOT': '3'}, True),
        ('800', {'FF': '2.0'}, True),
        ('799', {'NEIGETOT': '3', 'FF': '2.0'}, False),
        ('1500', {'T': '2.0'}, False),
        # a rain gauge
        ('1500', {'RR1': '0.0'}, True),
        ('', {'RR1': '0.0'}, False),
        # a snow station of an unknown elevation is kept, not a wind one
        ('', {'NEIGETOT': '3'}, True),
        ('', {'FF': '2.0'}, False),
    ],
)
def test_which_stations(elevation, fields, kept):
    row = {
        'NUM_POSTE': '06000001',
        'NOM_USUEL': 'X',
        'LAT': '44.0',
        'LON': '7.0',
        'ALTI': elevation,
        'AAAAMMJJHH': '2026121800',
        **fields,
    }
    stations, _ = meteofrance.scan(sample.file([row]))
    assert bool(stations) is kept


def _source_fields(station, lon, lat, o):
    """Return the fields of the source again, from what was stored."""
    found = {
        'NUM_POSTE': station.code,
        'NOM_USUEL': station.name,
        'LAT': lat,
        'LON': lon,
        'ALTI': station.elevation,
        'AAAAMMJJHH': o.time.astimezone(UTC).strftime('%Y%m%d%H'),
    }
    for name, column in meteofrance.COLUMNS.items():
        if getattr(o, column) is not None:
            found[name] = getattr(o, column)
    if o.new_snow is not None:
        name = {hours: name for name, hours in meteofrance.NEW_SNOW}[o.new_snow_hours]
        found[name] = o.new_snow
    extra = dict(o.extra or {})
    quality = extra.pop('Q', {})
    found.update(extra)
    common = quality.pop('*', None)
    if common is not None:
        for name in [n for n in found if f'Q{n}' in sample.header()]:
            found[f'Q{name}'] = common
    for name, code in quality.items():
        if code is None:
            found.pop(f'Q{name}', None)
        else:
            found[f'Q{name}'] = code
    return found


def _same(raw, value):
    return raw == value if isinstance(value, str) else float(raw) == value


def test_nothing_is_lost(db_session):
    harvest(db_session, sample.file())
    point = func.ST_Transform(WeatherStation.geom, 4326)
    for station_id in (sample.ISOLA, sample.AURON, sample.MILLEFONTS, sample.BESSANS):
        station, lon, lat = db_session.execute(
            select(WeatherStation, func.ST_X(point), func.ST_Y(point)).where(
                WeatherStation.id == station_id
            )
        ).one()
        rows = [r for r in sample.rows() if r['NUM_POSTE'] == station.code]
        assert len(times(db_session, station_id)) == len(rows)
        for row in rows:
            when = datetime.strptime(row['AAAAMMJJHH'], '%Y%m%d%H').replace(tzinfo=UTC)
            found = _source_fields(
                station,
                round(lon, 6),
                round(lat, 6),
                observation(db_session, station_id, when),
            )
            assert sorted(found) == sorted(row), (station_id, when)
            different = {
                name: (row[name], found[name])
                for name in row
                if not _same(row[name], found[name])
            }
            assert not different, (station_id, when)


def test_the_snow_of_isola(db_session):
    stored = harvest(db_session, sample.file())
    assert stored.published
    assert stored.state == {'url': NEW_URL, 'until': '2026-12-21T12:00:00+00:00'}
    assert observation(db_session, sample.ISOLA, utc(12, 18, 2)).snow_depth == 23
    assert observation(db_session, sample.ISOLA, utc(12, 19, 0)).snow_depth == 54
    station = db_session.get(WeatherStation, sample.ISOLA)
    assert station.latest['snow_depth']['time'] == '2026-12-19T02:00:00+00:00'
    assert station.last_observation == utc(12, 19, 2)


def test_days(db_session):
    harvest(db_session, sample.file())
    rows = [r for r in sample.rows() if r['NUM_POSTE'] == '06073005']
    # the Paris day: from 23:00 UTC the day before
    of_day = [r for r in rows if '2026121723' < r['AAAAMMJJHH'] <= '2026121822']
    summary = day(db_session, sample.ISOLA, date(2026, 12, 18))
    assert summary.source == 'observations'
    assert summary.observations == len(of_day)
    # 08:00 in Paris
    assert summary.snow_depth == float(sample.row('06073005', '2026121807')['NEIGETOT'])
    depths = [float(r['NEIGETOT']) for r in of_day]
    assert (summary.snow_depth_min, summary.snow_depth_max) == (
        min(depths),
        max(depths),
    )
    # the hour ending at midnight in Paris (23:00 UTC) is of the day before
    hours = [r for r in rows if '2026121800' <= r['AAAAMMJJHH'] <= '2026121823']
    assert summary.precipitation == pytest.approx(sum(float(r['RR1']) for r in hours))
    assert summary.temperature_min == min(float(r['TN']) for r in hours)
    assert summary.temperature_max == max(float(r['TX']) for r in hours)
    # measured over 6 hours, twice a day at most: no 24 h
    assert day(db_session, sample.BESSANS, date(2026, 12, 18)).new_snow_24h is None


def test_new_snow_and_doubtful_values(db_session):
    harvest(db_session, sample.file())
    bessans = observation(db_session, sample.BESSANS, utc(12, 18, 6))
    assert (bessans.new_snow, bessans.new_snow_hours) == (1, 6)
    auron = observation(db_session, sample.AURON, utc(12, 21, 10))
    assert auron.wind_direction == 0
    assert auron.suspect == ['wind_direction']
    assert auron.extra['Q']['DD'] == 2
    assert 'wind_direction' not in db_session.get(WeatherStation, sample.AURON).latest


@pytest.mark.parametrize(
    ('fields', 'new_snow', 'hours', 'left'),
    [
        ({'HNEIGEF': '12', 'HNEIGEFI3': '5', 'HNEIGEFI1': '2'}, 12, 6, ['I3', 'I1']),
        ({'HNEIGEF': '', 'HNEIGEFI3': '5', 'HNEIGEFI1': '2'}, 5, 3, ['I1']),
        ({'HNEIGEF': '', 'HNEIGEFI1': '2'}, 2, 1, []),
    ],
)
def test_one_new_snow_column(fields, new_snow, hours, left):
    # no file has HNEIGEFI3 or HNEIGEFI1 on 2026-12-24: added to a real row
    row = sample.row('73040400', '2026121806', **fields)
    header = sample.header()
    parsed = meteofrance.row_parser(header)([row.get(name, '') for name in header])
    assert (parsed.new_snow, parsed.new_snow_hours) == (new_snow, hours)
    assert [n.removeprefix('HNEIGEF') for n in parsed.extra if 'HNEIGEF' in n] == left


def test_quality_codes():
    header = ['NUM_POSTE', 'AAAAMMJJHH', 'T', 'QT', 'FF', 'QFF', 'RR1', 'QRR1']
    header += ['U', 'QU', 'TD', 'QTD', 'NOM_USUEL', 'LAT', 'LON', 'ALTI']
    header += [n for n in meteofrance.COLUMNS if n not in header]
    values = {
        'NUM_POSTE': '06000001',
        'AAAAMMJJHH': '2026121800',
        'T': '1.0',
        'QT': '9',
        'FF': '2.0',
        'QFF': '9',
        # a code without a value, even the common one
        'QRR1': '9',
        # a value without a code
        'U': '50',
        'TD': '-1.0',
        'QTD': '1',
    }
    parsed = meteofrance.row_parser(header)([values.get(n, '') for n in header])
    assert parsed.extra['Q'] == {'*': 9, 'RR1': 9, 'U': None, 'TD': 1}


def test_a_later_harvest_reads_the_last_30_days(db_session, now):
    old = sample.row('06073005', '2026121800', AAAAMMJJHH='2026110100')
    recent = sample.row('06073005', '2026121800')
    stored = harvest(db_session, sample.file([old, recent]))
    # corrected since, the old one beyond the window
    changed = [{**old, 'NEIGETOT': '1'}, {**recent, 'NEIGETOT': '24'}]
    # and a station not seen before: read as at a first harvest
    auron = sample.row('06120401', '2026122110', AAAAMMJJHH='2026110100')
    now['now'] += timedelta(days=1)
    harvest(db_session, sample.file([*changed, auron]), previous=stored.state)
    assert observation(db_session, sample.ISOLA, utc(12, 18)).snow_depth == 24
    # beyond the retention: a day, no observation
    assert observation(db_session, sample.ISOLA, utc(11, 1)) is None
    assert times(db_session, sample.AURON) == []
    assert day(db_session, sample.AURON, date(2026, 11, 1)) is not None
    assert day(db_session, sample.ISOLA, date(2026, 11, 1)).snow_depth == 23
    assert day(db_session, sample.ISOLA, date(2026, 12, 18)).snow_depth == 24


def test_a_window_after_a_stop(db_session, now):
    harvest(db_session, sample.file([sample.row('06073005', '2026121800')]))
    # not harvested since November: what came meanwhile is read
    missed = sample.row('06073005', '2026121800', AAAAMMJJHH='2026110100')
    latest = sample.row('06073005', '2026121800', AAAAMMJJHH='2026122300')
    harvest(
        db_session,
        sample.file([missed, latest]),
        previous={'until': '2026-11-10T00:00:00+00:00'},
    )
    assert day(db_session, sample.ISOLA, date(2026, 11, 1)).snow_depth == 23


def test_older_than_the_retention_summarised_only(db_session, monkeypatch):
    monkeypatch.setattr(days, 'RETENTION', timedelta(days=5))
    harvest(db_session, sample.file())
    kept = days.retention_start(NOW)
    assert kept == utc(12, 18, 23)
    assert min(times(db_session, sample.ISOLA)) == kept
    # 18 December is not stored, but summarised
    assert day(db_session, sample.ISOLA, date(2026, 12, 18)).snow_depth == 39
    assert times(db_session, sample.MILLEFONTS)[0] == kept
    # again, its window reaching before the retention: nothing comes back
    harvest(db_session, sample.file(), previous={'until': '2026-12-21T12:00:00+00:00'})
    assert min(times(db_session, sample.ISOLA)) == kept


@pytest.mark.parametrize(
    ('content', 'message'),
    [
        (sample.file([]), 'no observations'),
        (
            sample.file(
                [
                    sample.row('06073005', '2026121800'),
                    sample.row('06153400', '2026121800'),
                    sample.row('06073005', '2026121801'),
                ]
            ),
            'apart',
        ),
        (
            sample.file(
                [
                    sample.row('06073005', '2026121801'),
                    sample.row('06073005', '2026121800'),
                ]
            ),
            'comes after',
        ),
        (gzip.compress(b'NUM_POSTE;NOM_USUEL\n'), 'no column'),
    ],
)
def test_unreadable_files_fail(db_session, content, message):
    with pytest.raises(ValueError, match=message):
        harvest(db_session, content)


def answers(monkeypatch, by_url):
    """Fake the server: {url: (status, content, headers)}; return the calls."""
    calls = []

    def get(url, headers, **kwargs):
        calls.append((url, headers))
        status, content, answer = by_url.get(url, (404, b'<Error/>', {}))
        response = Mock(status_code=status, ok=status < 400, headers=answer)
        response.iter_content.return_value = iter([content[:2], content[2:]])
        response.raise_for_status.side_effect = (
            requests.HTTPError(f'{status}') if status >= 400 else None
        )
        response.__enter__ = lambda self: self
        response.__exit__ = lambda *args: False
        return response

    monkeypatch.setattr(meteofrance.requests, 'get', get)
    return calls


def fetch(state=None):
    return meteofrance.MeteoFranceStationsHarvester().fetch('06', state or State())


def test_the_name_of_the_year_before(monkeypatch, now):
    now['now'] = datetime(2027, 1, 2, 8, tzinfo=UTC)
    calls = answers(monkeypatch, {NEW_URL: (200, b'data', {'ETag': '"a"'})})
    state = State(etag='"a0"', data={'url': NEW_URL})
    payload = fetch(state)
    assert (payload.content, payload.url, payload.etag) == (b'data', NEW_URL, '"a"')
    assert payload.previous == {'url': NEW_URL}
    # the ETag of the old file is not sent for the new name
    assert [url for url, _ in calls] == [NEXT_URL, NEW_URL]
    assert 'If-None-Match' not in calls[0][1]
    assert calls[1][1]['If-None-Match'] == '"a0"'


def test_the_new_name_when_it_comes(monkeypatch, now):
    now['now'] = datetime(2027, 1, 5, 8, tzinfo=UTC)
    calls = answers(monkeypatch, {NEXT_URL: (200, b'new', {})})
    assert fetch(State(etag='"a0"', data={'url': NEW_URL})).url == NEXT_URL
    assert len(calls) == 1
    assert 'If-None-Match' not in calls[0][1]


def test_not_modified(monkeypatch):
    calls = answers(monkeypatch, {NEW_URL: (304, b'', {})})
    with pytest.raises(NotModified):
        fetch(State(last_modified='Thu', data={'url': NEW_URL}))
    assert calls[0][1]['If-Modified-Since'] == 'Thu'


@pytest.mark.parametrize(
    ('by_url', 'error'),
    [
        # both names missing is not an empty file
        ({}, ValueError),
        ({NEW_URL: (500, b'oops', {})}, requests.HTTPError),
        ({NEW_URL: (403, b'', {})}, requests.HTTPError),
    ],
)
def test_no_file_fails(monkeypatch, by_url, error):
    answers(monkeypatch, by_url)
    with pytest.raises(error):
        fetch()


def test_through_the_runner(monkeypatch, harvest_session, clock):
    clock.now = NOW
    content = sample.file()
    calls = answers(monkeypatch, {NEW_URL: (200, content, {'ETag': '"a"'})})
    harvester = meteofrance.MeteoFranceStationsHarvester()
    monkeypatch.setattr(harvester, 'sources', lambda: ['06'])
    runner.harvest_tick(all_harvesters=[harvester], workers=1)
    source = harvest_session.get(HarvestSource, 'weather.meteofrance:06')
    assert (source.error_count, source.last_error) == (0, None)
    assert source.state['url'] == NEW_URL
    # once a day: tomorrow after the files are written
    assert source.next_run_at == datetime(2026, 12, 25, 7, 15, tzinfo=UTC)
    assert times(harvest_session, sample.ISOLA)
    answers(monkeypatch, {NEW_URL: (304, b'', {})})
    clock.now = datetime(2026, 12, 25, 7, 15, tzinfo=UTC)
    runner.harvest_tick(all_harvesters=[harvester], workers=1)
    harvest_session.expire_all()
    # not there yet: asked again an hour later
    assert source.next_run_at == datetime(2026, 12, 25, 8, 15, tzinfo=UTC)
    assert len(calls) == 1


def test_switched_off_by_default(settings):
    names = [h.name for h in runner.harvesters()]
    assert 'weather.meteofrance' in names
    root = Path(__file__).parents[3]
    # said "false": an empty value would follow harvest.enabled, on in production
    defaults = (root / 'config' / 'env.default').read_text().splitlines()
    assert 'harvest_weather_meteofrance_enabled="false"' in defaults
    key = 'harvest.weather.meteofrance.enabled'
    line = f'{key} = {{harvest_weather_meteofrance_enabled}}'
    assert line in (root / 'common.ini.in').read_text().splitlines()
    assert not runner.harvest_enabled(
        {**settings, 'harvest.enabled': 'true', key: 'false'}, 'weather.meteofrance'
    )
    harvester = meteofrance.MeteoFranceStationsHarvester()
    assert harvester.url('06') == NEW_URL
    assert harvester.host('06') == 'meteofrance.s3.sbg.io.cloud.ovh.net'
    assert len(harvester.sources()) == len(set(harvester.sources())) == 37
