"""The harvesters of ARPA Lombardia, on answers cut from the real ones.

data/arpa_lombardia_sensors.csv: Oltre il Colle (1077, 1138 m), Cavargna
(1222, 1100 m, its snow sensor out of order), Valfurva (92, 2300 m, with a
river sensor) and Pian Camuno (1583, 600 m). data/arpa_lombardia_data.csv:
1077 and 1222 on 26 December 2026 from 16:00 to 18:00 (UTC+1).
"""

import csv
import io
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import Payload, State
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401
from c2corg_api.tests.weather_stations import providers
from c2corg_api.tests.weather_stations.providers import utc
from c2corg_api.weather_stations import arpa_lombardia as arpa
from c2corg_api.weather_stations import feeds

NOW = utc(2026, 12, 26, 19)
SINCE = utc(2026, 12, 26, 15)


@pytest.fixture(autouse=True)
def now(monkeypatch):
    providers.freeze(monkeypatch, NOW)


def sensors_csv():
    return providers.content('arpa_lombardia_sensors.csv')


def data_csv():
    return providers.content('arpa_lombardia_data.csv')


def records():
    return list(csv.DictReader(io.StringIO(data_csv().decode())))


def csv_of(rows):
    text = io.StringIO()
    writer = csv.DictWriter(text, list(records()[0]))
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().encode()


def store_list(session, content=None):
    harvester = arpa.ArpaLombardiaStationsHarvester()
    with patch.object(feeds.requests, 'get') as get:
        get.return_value = providers.response(content or sensors_csv())
        payload = harvester.fetch('stations', State())
    return harvester.store(session, 'stations', payload)


def sensors(state):
    return {sensor: tuple(found) for sensor, found in state['sensors'].items()}


def store_data(session, state, content=None, since=SINCE, settings=None):
    payload = arpa.DataPayload(
        content or data_csv(), since=since, sensors=sensors(state)
    )
    harvester = arpa.ArpaLombardiaObservationsHarvester(settings)
    return harvester.store(session, 'data', payload)


def test_stations(db_session):
    stored = store_list(db_session)
    assert stored.state['codes'] == ['1077', '1222', '92']
    found = providers.stations(db_session, 'arpa_lombardia')
    assert set(found) == {'92', '1077', '1222'}
    station = found['1077']
    assert (station.name, station.country, station.elevation, station.kind) == (
        'Oltre il Colle Zambla',
        'IT',
        1138,
        'automatic',
    )
    assert (station.attribution, station.license) == ('ARPA Lombardia', 'CC0 1.0')
    assert station.sensors == [
        'humidity',
        'precipitation',
        'snow_depth',
        'temperature',
        'wind',
    ]
    assert station.extra['provincia'] == 'BG'
    assert station.extra['sensori']['Altezza Neve'] == '9037'
    assert station.extra['sensori']['Radiazione Globale'] == '14019'
    # the river is out of scope
    assert 'Livello Idrometrico' not in found['92'].extra['sensori']
    assert stored.state['sensors']['9037'] == ['1077', 'Altezza Neve']


def test_one_row_an_hour(db_session):
    state = store_list(db_session).state
    stored = store_data(db_session, state)
    assert stored.published
    assert stored.state == {'until': '2026-12-26T18:00:00+01:00'}
    rows = providers.observations(db_session, 'arpa_lombardia:1077')
    # UTC+1: the hours ending at 17:00 and 18:00 local
    assert sorted(rows) == [utc(2026, 12, 26, 16), utc(2026, 12, 26, 17)]
    row = rows[utc(2026, 12, 26, 16)]
    at = {
        (r['idsensore'], r['idoperatore']): float(r['valore'])
        for r in records()
        if r['data'] == '2026-12-26T17:00:00.000'
    }
    assert row.snow_depth == at['9037', '1']
    assert row.temperature == pytest.approx(at['14014', '1'])
    assert row.humidity == at['14001', '1']
    assert row.wind_speed == pytest.approx(at['14006', '1'])
    hour = [
        r
        for r in records()
        if '2026-12-26T16:00:00.000' < r['data'] <= '2026-12-26T17:00:00.000'
    ]
    gusts = {
        r['data']: float(r['valore'])
        for r in hour
        if (r['idsensore'], r['idoperatore']) == ('14006', '3')
    }
    assert row.wind_gust == pytest.approx(max(gusts.values()))
    directions = {
        r['data']: float(r['valore'])
        for r in hour
        if (r['idsensore'], r['idoperatore']) == ('14007', '3')
    }
    strongest = [t for t, v in gusts.items() if v == max(gusts.values())]
    assert row.wind_gust_direction == directions[max(strongest)]
    rain = [float(r['valore']) for r in hour if r['idsensore'] == '14018']
    assert len(rain) == 6
    assert row.precipitation_1h == pytest.approx(sum(rain))
    assert row.extra['Radiazione Globale'] == at['14019', '1']


def test_no_summer_time():
    """`data` is UTC+1 in summer too, not the clock of Milan."""
    row = records()[0] | {'data': '2026-07-14T14:00:00.000'}
    state = {row['idsensore']: ('1077', 'Temperatura')}
    _, first, last = arpa.readings(csv_of([row]), state)
    assert first == last == utc(2026, 7, 14, 13)


def test_missing_is_null(db_session):
    state = store_list(db_session).state
    store_data(db_session, state)
    row = providers.observations(db_session, 'arpa_lombardia:1222')[
        utc(2026, 12, 26, 16)
    ]
    # -999, state NA: no depth, never 0
    assert row.snow_depth is None
    assert row.temperature == pytest.approx(6.2)
    assert not row.suspect


def measure(sensor, value, time='17:00', operator='1', state='VA'):
    return {
        'idsensore': sensor,
        'data': f'2026-12-26T{time}:00.000',
        'valore': value,
        'idoperatore': operator,
        'stato': state,
    }


def test_codes_and_states(db_session):
    state = store_list(db_session).state
    rows = [
        # the window starts: a first measure of another station
        measure('9020', '1', '16:10'),
        measure('9037', '-15'),
        measure('14014', '3.5', state='NI'),
        measure('14001', '-9999', state='NA'),
        measure('14006', '0.2'),
        # calm, and variable: no degrees
        measure('14007', '777'),
        measure('14007', '888', operator='3'),
        measure('14006', '1.5', operator='3'),
        measure('14019', '12'),
    ]
    store_data(db_session, state, csv_of(rows))
    (row,) = providers.observations(db_session, 'arpa_lombardia:1077').values()
    assert (row.wind_direction, row.wind_gust_direction) == (None, None)
    assert row.extra == {
        'Direzione Vento': 777,
        'Direzione Vento 3': 888,
        'Radiazione Globale': 12,
        'stato': {'Temperatura': 'NI'},
    }
    assert row.humidity is None
    # doubted by ARPA (and so the extremes of this only reading), and implausible
    assert row.suspect == [
        'snow_depth',
        'temperature',
        'temperature_max',
        'temperature_min',
    ]


def test_a_rain_gauge_of_a_minute(db_session):
    state = store_list(db_session).state
    minutes = [measure('14018', '0.1', f'16:{m:02}', '4') for m in range(1, 60)] + [
        measure('14018', '0.1', '17:00', '4')
    ]
    store_data(db_session, state, csv_of(minutes))
    hour = utc(2026, 12, 26, 16)
    rows = providers.observations(db_session, 'arpa_lombardia:1077')
    assert rows[hour].precipitation_1h == pytest.approx(6.0)
    # one minute missing, and a temperature: no sum, the row is replaced
    del minutes[10]
    store_data(db_session, state, csv_of([*minutes, measure('14014', '2')]))
    row = providers.observations(db_session, 'arpa_lombardia:1077')[hour]
    assert (row.precipitation_1h, row.temperature) == (None, 2)


def test_a_rain_gauge_missing_every_other_value(db_session):
    state = store_list(db_session).state
    # every 10 minutes, -999 one time out of two: not a gauge of 20 minutes
    rows = [
        measure('14018', '0.2' if i % 2 else '-999', time, '4')
        for i, time in enumerate(('16:10', '16:20', '16:30', '16:40', '16:50', '17:00'))
    ]
    store_data(db_session, state, csv_of([*rows, measure('14014', '2')]))
    row = providers.observations(db_session, 'arpa_lombardia:1077')[
        utc(2026, 12, 26, 16)
    ]
    assert (row.precipitation_1h, row.temperature) == (None, 2)


def test_a_month_which_starts_in_the_window(db_session):
    state = store_list(db_session).state
    # asked from 6 hours before, the dataset starts at 00:00 of the 1st
    rows = [
        {**measure('14006', str(i), operator='3'), 'data': time}
        for i, time in enumerate(('2026-12-01T00:00:00.000', '2026-12-01T01:00:00.000'))
    ]
    store_data(db_session, state, csv_of(rows), since=utc(2026, 11, 30, 18))
    found = providers.observations(db_session, 'arpa_lombardia:1077')
    # the hour ending at midnight is not whole
    assert sorted(found) == [utc(2026, 12, 1)]


@pytest.mark.parametrize(
    ('until', 'expected'),
    [
        # at first: 3 days
        (None, utc(2026, 12, 23, 19)),
        # the data 2 hours behind: 6 hours
        # sensors behind the newest one: 8 hours before it
        ('2026-12-26T18:00:00+01:00', utc(2026, 12, 26, 9)),
        # after a gap, or a feed behind: from a while before
        ('2026-12-25T18:00:00+01:00', utc(2026, 12, 25, 9)),
        # never further
        ('2026-12-01T18:00:00+01:00', utc(2026, 12, 23, 19)),
    ],
)
def test_the_window_asked(until, expected):
    assert arpa.window_start(NOW, until) == expected


def test_the_query(db_session):
    state = store_list(db_session).state
    harvester = arpa.ArpaLombardiaObservationsHarvester(
        {'weather_stations.arpa_lombardia.stations': '1222'}
    )
    with (
        patch.object(
            harvester, '_sensors', return_value={'9020': ('1222', 'Temperatura')}
        ),
        patch.object(
            feeds.requests, 'get', return_value=providers.response(data_csv())
        ) as get,
    ):
        fetched = harvester.fetch(
            'data', State(data={'until': '2026-12-26T18:00:00+01:00'})
        )
    query = parse_qs(urlsplit(get.call_args.args[0]).query)
    # UTC+1
    assert query['$where'] == ["idsensore in ('9020') AND data > '2026-12-26T10:00:00'"]
    assert query['$limit'] == [str(arpa.DATA_LIMIT)]
    assert fetched.since == utc(2026, 12, 26, 9)
    assert state['codes']


def test_a_broken_feed(db_session, monkeypatch):
    state = store_list(db_session).state
    with pytest.raises(ValueError, match='no data'):
        store_data(db_session, state, csv_of([]))
    with pytest.raises(ValueError, match='no column'):
        store_data(db_session, state, b'"error"\n"x"\n')
    monkeypatch.setattr(arpa, 'DATA_LIMIT', 5)
    with pytest.raises(ValueError, match='limit'):
        store_data(db_session, state)
    with pytest.raises(ValueError, match='no column'):
        arpa.kept_stations(b'<html></html>')
    header = sensors_csv().splitlines()[0]
    with pytest.raises(ValueError, match='no station'):
        store_list(db_session, header)


def test_a_list_halved(db_session):
    harvester = arpa.ArpaLombardiaStationsHarvester()
    db_session.add(
        HarvestSource(
            id=harvester.source_id('stations'),
            harvester=harvester.name,
            next_run_at=NOW,
            state={'codes': ['x'] * 66},
        )
    )
    db_session.flush()
    with pytest.raises(ValueError, match='66 before'):
        store_list(db_session)


def answers(url, **kwargs):
    if url.startswith(arpa.SENSORS_URL):
        return providers.response(sensors_csv())
    return providers.response(data_csv())


def test_harvested_by_the_runner(harvest_session, clock, monkeypatch):  # noqa: F811
    clock.now = NOW
    harvesters = [
        arpa.ArpaLombardiaStationsHarvester(),
        arpa.ArpaLombardiaObservationsHarvester(),
    ]
    with patch.object(feeds.requests, 'get', side_effect=answers):
        runner.harvest_tick(all_harvesters=harvesters, workers=1)
        # the data once the list is read
        clock.now += runner.SYNC_EVERY + timedelta(minutes=1)
        providers.freeze(monkeypatch, clock.now)
        runner.harvest_tick(all_harvesters=harvesters, workers=1)
    found = providers.sources(harvest_session)
    assert set(found) == {
        'weather.arpa_lombardia.stations:stations',
        'weather.arpa_lombardia.observations:data',
    }
    for source in found.values():
        assert (source.error_count, source.last_error) == (0, None)
    assert providers.observations(harvest_session, 'arpa_lombardia:1077')


def test_switched_off_by_default():
    providers.check_switched_off(
        'arpa_lombardia',
        ['weather.arpa_lombardia.stations', 'weather.arpa_lombardia.observations'],
    )


def test_payloads():
    assert arpa.ArpaLombardiaObservationsHarvester().keep_payloads_days == 0
    assert isinstance(arpa.DataPayload(b''), Payload)
