"""What the harvesters of the open-data providers share (weather_stations.feeds)."""

import gzip
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from unittest.mock import Mock, patch

import pytest
import requests
from sqlalchemy import select

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import NotModified, State
from c2corg_api.models.weather_station import (
    WeatherObservation,
    WeatherObservationDay,
    WeatherStation,
)
from c2corg_api.weather_stations import days, feeds, store
from c2corg_api.weather_stations.model import MANUAL, Observation, Station
from c2corg_api.web import weather_stations as views

NOW = datetime(2026, 12, 26, 20, 0, tzinfo=UTC)
TEN = timedelta(minutes=10)
STATION = Station(
    provider='slf',
    code='DAV2',
    name='Bärentälli',
    country='CH',
    lon=9.82,
    lat=46.7,
    elevation=2558,
    attribution='SLF',
    license='CC BY 4.0',
    sensors=('snow_depth',),
)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(store, '_now', lambda: NOW)
    monkeypatch.setattr(feeds, 'now', lambda: NOW)


def at(hour, minute=0, day=26):
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


def reading(moment, extra=None, suspect=(), **values):
    return feeds.Reading(moment, values, extra or {}, frozenset(suspect))


def every_ten(first, last, **values):
    """Return readings every 10 minutes, a value of each being its index."""
    found, moment, i = [], first, 0
    while moment <= last:
        found.append(
            reading(
                moment,
                **{
                    name: value(i) if callable(value) else value
                    for name, value in values.items()
                },
            )
        )
        moment += TEN
        i += 1
    return found


def hourly(readings, covered_from=None, step=TEN):
    covered_from = covered_from or at(0)
    rows = feeds.hourly('slf:DAV2', readings, covered_from, step)
    return {row.time: row for row in rows}


def test_read_at_the_hour_and_over_the_hour():
    readings = every_ten(
        at(9, 10),
        at(10),
        snow_depth=lambda i: 50 + i,
        temperature=lambda i: -5 + i,
        wind_speed=lambda i: i,
        wind_direction=lambda i: 10 * i,
        humidity=80,
        wind_gust=lambda i: [3, 9, 4, 9, 2, 1][i],
        wind_gust_direction=lambda i: 100 + i,
        precipitation=0.1,
    )
    readings[-1].extra['TS0'] = -1
    readings[0].extra['TS0'] = -9
    row = hourly(readings)[at(10)]
    assert (row.station_id, row.time) == ('slf:DAV2', at(10))
    # those of the reading at the hour
    assert (row.snow_depth, row.temperature, row.humidity) == (55, 0, 80)
    assert (row.wind_speed, row.wind_direction) == (5, 50)
    assert row.extra == {'TS0': -1}
    # those of the hour: the last of the two strongest gusts, with its direction
    assert (row.wind_gust, row.wind_gust_direction) == (9, 103)
    assert (row.temperature_min, row.temperature_max) == (-5, 0)
    assert row.precipitation_1h == 0.6
    assert row.suspect == frozenset()


def test_the_extremes_of_the_provider_first():
    readings = [
        reading(at(9, 30), temperature=0, temperature_min=-4, temperature_max=1),
        reading(at(10), temperature=2, temperature_min=-1, temperature_max=3),
    ]
    row = hourly(readings)[at(10)]
    assert (row.temperature_min, row.temperature_max) == (-4, 3)


def test_no_reading_at_the_hour():
    row = hourly([reading(at(9, 50), snow_depth=10, wind_gust=4), reading(at(11))])[
        at(10)
    ]
    assert (row.snow_depth, row.extra, row.wind_gust) == (None, None, 4)


def test_precipitation_only_when_no_interval_is_missing():
    readings = every_ten(at(9, 10), at(11), precipitation=0.2)
    del readings[2]
    found = hourly(readings)
    assert found[at(10)].precipitation_1h is None
    assert found[at(11)].precipitation_1h == 1.2


def test_only_the_hours_ended():
    readings = every_ten(at(9, 10), at(10, 40), wind_gust=1)
    assert list(hourly(readings)) == [at(10)]
    assert hourly([]) == {}


def test_only_the_hours_the_window_covers_entirely():
    readings = every_ten(at(9, 30), at(12), wind_gust=1)
    # everything after 09:20 is there: (09:00, 10:00] is not
    assert list(hourly(readings, covered_from=at(9, 20))) == [at(11), at(12)]
    assert list(hourly(readings, covered_from=at(9))) == [at(10), at(11), at(12)]


def test_a_doubtful_value_only_when_there_is_no_other():
    readings = [
        reading(at(9, 30), wind_gust=12, temperature=-3, precipitation=0.1),
        reading(at(9, 40), wind_gust=90, precipitation=-1, suspect=('wind_gust',)),
        # implausible: more than model.PLAUSIBLE
        reading(at(9, 50), wind_gust=400, temperature=-80),
    ]
    # not ended yet
    assert hourly(readings) == {}
    readings.append(reading(at(10), temperature=-2))
    row = hourly(readings, step=None)[at(10)]
    assert (row.wind_gust, row.temperature_min) == (12, -3)
    assert row.suspect == frozenset()
    row = hourly(
        [reading(at(10), wind_gust=90, suspect=('wind_gust',), temperature=-80)]
    )[at(10)]
    assert (row.wind_gust, row.temperature_min) == (90, -80)
    assert row.all_suspect() == [
        'temperature',
        'temperature_max',
        'temperature_min',
        'wind_gust',
    ]


def test_the_readings_of_two_series_at_a_time_are_one():
    readings = [
        reading(at(10), snow_depth=20, extra={'a': 1}),
        reading(at(10), precipitation=0.5, extra={'b': 2}),
    ]
    row = hourly(readings, step=timedelta(hours=1))[at(10)]
    assert (row.snow_depth, row.precipitation_1h) == (20, 0.5)
    assert row.extra == {'a': 1, 'b': 2}


def stored(session):
    session.expire_all()
    return {
        row.time: (row.precipitation_1h, row.wind_gust, row.snow_depth)
        for row in session.scalars(select(WeatherObservation))
    }


def test_a_later_window_does_not_destroy_the_first_hours(db_session):
    store.save_stations(db_session, [STATION])
    values = {'precipitation': 0.5, 'wind_gust': lambda i: i % 6, 'snow_depth': 30}
    first = every_ten(at(8, 10), at(12), **values)
    store.save_observations(db_session, hourly(first, covered_from=at(8)).values())
    assert stored(db_session)[at(10)] == (3.0, 5, 30)
    # the window moved: it starts in the middle of the hour ending at 10:00
    second = [r for r in every_ten(at(8, 10), at(13), **values) if r.time > at(9, 30)]
    rows = hourly(second, covered_from=at(9, 30))
    assert list(rows) == [at(11), at(12), at(13)]
    store.save_observations(db_session, rows.values())
    found = stored(db_session)
    assert list(sorted(found)) == [at(9), at(10), at(11), at(12), at(13)]
    # in float32
    assert found[at(9)][0] == found[at(10)][0] == 3.0


def test_kept():
    assert feeds.kept(800, ('snow_depth',))
    assert feeds.kept(2000, ('wind', 'temperature'))
    assert feeds.kept(2000, ('temperature', 'precipitation'))
    assert not feeds.kept(2000, ('temperature', 'humidity'))
    assert not feeds.kept(None, ('precipitation',))
    assert not feeds.kept(799, ('snow_depth', 'wind'))
    assert feeds.kept(None, ('snow_depth',))
    assert not feeds.kept(None, ('wind',))


def test_a_silent_sensor_stays(db_session):
    selected = feeds.save_selected(db_session, None, 'slf', [STATION])
    assert list(selected) == ['DAV2']
    silent = Station(**{**STATION.__dict__, 'sensors': ()})
    selected = feeds.save_selected(db_session, {}, 'slf', [silent])
    assert selected['DAV2'].sensors == ('snow_depth',)
    db_session.expire_all()
    assert db_session.get(WeatherStation, 'slf:DAV2').sensors == ['snow_depth']


def test_a_subset_of_the_stations(db_session):
    other = Station(**{**STATION.__dict__, 'code': 'VSC1'})
    settings = {'weather_stations.slf.stations': 'VSC1, XXX'}
    assert list(feeds.save_selected(db_session, settings, 'slf', [STATION, other])) == [
        'VSC1'
    ]
    assert db_session.get(WeatherStation, 'slf:DAV2') is None


def test_a_list_halved():
    feeds.check_list(5, 10, 'x')
    feeds.check_list(5, 0, 'x')
    for count, before in ((0, 0), (4, 10)):
        with pytest.raises(ValueError, match='x: '):
            feeds.check_list(count, before, 'x')


def test_older_than_the_retention_is_not_stored(db_session):
    store.save_stations(db_session, [STATION])
    old = Observation('slf:DAV2', NOW - timedelta(days=40), snow_depth=1)
    new = Observation('slf:DAV2', NOW - timedelta(days=1), snow_depth=2)
    assert feeds.save_observations(db_session, {}, [old, new]) == 1
    assert list(stored(db_session)) == [new.time]


def test_a_few_stations_ahead_of_the_clock_are_left_out():
    good = [Observation(f'slf:{i}', NOW, snow_depth=1) for i in range(19)]
    ahead = Observation('slf:x', NOW + timedelta(hours=1), snow_depth=1)
    assert feeds.on_time([*good, ahead], 'x') == good
    # all of them: a wrong time zone, left to save_observations to refuse
    assert feeds.on_time([ahead], 'x') == [ahead]


def test_numbers():
    assert [feeds.number(v) for v in ('1.5', 2, '-0', 0)] == [1.5, 2, -0.0, 0]
    for value in (None, '', 'x', 'nan', float('inf'), True):
        assert feeds.number(value) is None


def test_values_of_extra():
    for text, expected in (('1', 1), ('1.5', 1.5), ('-0.2', -0.2), ('x', 'x')):
        found = feeds.value(text)
        assert (found, type(found)) == (expected, type(expected))
    # they could not be written back the same
    for text in ('007', '1.50', '1e3', 'nan', ''):
        assert feeds.value(text) == text


def response(content=b'{}', status=200, headers=None):
    answer = Mock(status_code=status, headers=headers or {})
    answer.__enter__ = Mock(return_value=answer)
    answer.__exit__ = Mock(return_value=False)
    answer.raw.read1.side_effect = [content, b'']
    if status >= 400:
        answer.raise_for_status.side_effect = requests.HTTPError(str(status))
    return answer


def test_get():
    answer = response(headers={'ETag': '"a"'})
    with patch.object(feeds.requests, 'get', return_value=answer) as get:
        payload = feeds.get('https://example.org/a', State(etag='"0"'))
    assert (payload.content, payload.etag) == (b'{}', '"a"')
    headers = get.call_args.kwargs['headers']
    assert headers['If-None-Match'] == '"0"'
    assert headers['User-Agent'] == feeds.USER_AGENT
    with patch.object(feeds.requests, 'get', return_value=response(status=304)):
        with pytest.raises(NotModified):
            feeds.get('https://example.org/a', State())
    with patch.object(feeds.requests, 'get', return_value=response(status=500)):
        with pytest.raises(requests.HTTPError):
            feeds.get('https://example.org/a')
    with patch.object(feeds.requests, 'get', return_value=response(b'12345')):
        with pytest.raises(ValueError, match='more than 4 bytes'):
            feeds.get('https://example.org/a', max_bytes=4)


@pytest.fixture
def serve(monkeypatch):
    """Serve GET requests with a function writing the answer, on a real socket."""
    # the suite's requests.get is for Navitia only
    monkeypatch.setattr(feeds.requests, 'get', requests.api.get)
    servers = []

    def start(write):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                try:
                    write(self)
                except OSError:
                    # the client left
                    pass

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        servers.append(server)
        Thread(target=server.serve_forever, daemon=True).start()
        return f'http://127.0.0.1:{server.server_port}/'

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_get_a_server_trickling_bytes(serve, monkeypatch):
    monkeypatch.setattr(feeds, 'FETCH_SECONDS', 0.3)

    def write(handler):
        handler.send_response(200)
        handler.end_headers()
        for _ in range(40):
            handler.wfile.write(b'x')
            handler.wfile.flush()
            sleep(0.1)

    url = serve(write)
    started = monotonic()
    with pytest.raises(ValueError, match='not downloaded within'):
        feeds.get(url)
    # not the 4 seconds the whole answer takes
    assert monotonic() - started < 2


def test_get_a_compressed_answer(serve):
    content = b'0123456789' * 100_000

    def write(handler):
        body = gzip.compress(content)
        handler.send_response(200)
        handler.send_header('Content-Encoding', 'gzip')
        handler.send_header('Content-Length', str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)

    assert feeds.get(serve(write)).content == content


def test_combined_files():
    payload = feeds.combined(a=b'[1]', b=b'{"c":2}')
    assert payload.content == b'{"a":[1],"b":{"c":2}}'


# the days of the stations read by an observer (rule of weather_stations.days)


def day_of_readings(manual, *observations):
    (summary,) = days.summarize(observations, manual)
    return summary['snow_depth']


def test_the_depth_of_a_manual_station_without_an_early_reading():
    late = Observation('slf:DAV2', at(9), snow_depth=40)
    later = Observation('slf:DAV2', at(14), snow_depth=35)
    assert day_of_readings((), late, later) is None
    assert day_of_readings(['slf:DAV2'], late, later) == 40
    assert day_of_readings(['slf:other'], late, later) is None
    # the morning first
    early = Observation('slf:DAV2', at(6), snow_depth=42)
    assert day_of_readings(['slf:DAV2'], early, late) == 42


def test_the_job_knows_the_manual_stations(db_session):
    manual = Station(**{**STATION.__dict__, 'kind': MANUAL})
    store.save_stations(db_session, [manual])
    store.save_observations(db_session, [Observation(manual.id, at(9), snow_depth=40)])
    days.refresh(db_session, manual.id, at(9).date(), at(9).date())
    day = db_session.scalars(select(WeatherObservationDay)).one()
    assert day.snow_depth == 40


# the key of the list of the stations


def test_the_list_is_built_again_once_in_ten_minutes_at_most():
    def key(updated, now):
        with patch.object(views, '_now', return_value=now):
            return views._list_time(updated)

    assert key(None, at(12)) is None
    built = key(at(12, 1), at(12, 2))
    # changing every minute: the same key until the next 10 minutes
    assert key(at(12, 9), at(12, 9)) == built
    assert key(at(12, 9), at(12, 10)) != built
    # then nothing changes: the key does not move any more
    assert key(at(12, 9), at(12, 10)) == key(at(12, 9), at(19)) == at(12, 10)
    # a change after a quiet time is seen at once
    assert key(at(18, 55), at(19)) != key(at(12, 9), at(12, 10))


# docs/harvest.md, "Weather stations (other open data)": the days payloads are kept
PAYLOADS_KEPT = {
    'weather.slf.imis': 0,
    'weather.slf.study_plot': 1,
    'weather.meteoswiss.stations': 1,
    'weather.meteoswiss.smn': 1,
    'weather.meteoswiss.nime': 7,
    'weather.arpa_lombardia.stations': 1,
    'weather.arpa_lombardia.observations': 0,
    'weather.bolzano': 1,
    'weather.meteotrentino.stations': 1,
    'weather.meteotrentino.observations': 0,
    'weather.meteotrentino.snow_plots': 1,
    'weather.tirol': 1,
    'weather.geosphere.stations': 1,
    'weather.geosphere.observations': 0,
}


def test_payloads_kept():
    kept = {h.name: h.keep_payloads_days for h in runner.harvesters()}
    assert {name: kept[name] for name in PAYLOADS_KEPT} == PAYLOADS_KEPT
