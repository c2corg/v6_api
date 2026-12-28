"""The harvesters of ARPA Piemonte, on files cut from the real ones."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
from sqlalchemy import func, select

from c2corg_api.harvest import runner
from c2corg_api.harvest.harvester import NotModified, Payload, State
from c2corg_api.models.harvest import HarvestSource
from c2corg_api.models.weather_station import WeatherObservation, WeatherStation
from c2corg_api.tests.harvest.conftest import clock, harvest_session  # noqa: F401
from c2corg_api.weather_stations import arpa_piemonte as arpa
from c2corg_api.weather_stations import store
from c2corg_api.weather_stations.model import Observation

DATA = Path(__file__).parent / 'data'
# when the samples were fetched
NOW = datetime(2026, 12, 24, 20, 12, tzinfo=UTC)
WRITTEN = 'Thu, 24 Dec 2026 20:02:35 GMT'
FILES = ('PIE_001', 'PIE_007', 'VDA_1040', 'LIG_ALTOM')


@pytest.fixture(autouse=True)
def now(monkeypatch):
    monkeypatch.setattr(store, '_now', lambda: NOW)
    # the fixture list has a few stations only
    monkeypatch.setattr(arpa, 'MIN_SNOW_STATIONS', 3)


def content(name):
    return (DATA / f'arpa_piemonte_{name}.json').read_bytes()


def document(code):
    return json.loads(content(code))


def payload(data, last_modified=WRITTEN):
    if not isinstance(data, bytes):
        data = json.dumps(data).encode()
    return Payload(data, 'application/json', '"v1"', last_modified)


def entries():
    return json.loads(content('stations'))


def response(data, status=200, **headers):
    answer = Mock(status_code=status, ok=status < 400, content=data, headers=headers)
    if status >= 400:
        answer.raise_for_status.side_effect = requests.HTTPError(str(status))
    return answer


def save_list(session):
    stations = [arpa.station_of(e) for e in arpa.kept_stations(content('stations'))]
    store.save_stations(session, stations)


def rows(session, code):
    session.expire_all()
    query = select(WeatherObservation).where(
        WeatherObservation.station_id == f'arpa_piemonte:{code}'
    )
    return {row.time: row for row in session.scalars(query)}


def store_file(session, code, data=None, last_modified=WRITTEN):
    return arpa.ArpaPiemonteObservationsHarvester().store(
        session, code, payload(data or content(code), last_modified)
    )


# the station list


def test_stations_kept():
    kept = [
        entry['IDRETE_CODSTAZ'] for entry in arpa.kept_stations(content('stations'))
    ]
    # not PIE_107 (579 m), PIE_127 (773 m), VDA_4090 (545 m), nor the stations
    # without a snow sensor (the buoy LIG_BOACM, VDA_1080 has one)
    snow = [
        e['IDRETE_CODSTAZ'] for e in entries() if 'N' in e['TIPO'] and e['QUOTA'] >= 800
    ]
    assert kept == sorted(snow)
    assert {code.split('_')[0] for code in kept} == {'PIE', 'LIG', 'VDA'}
    assert not {'PIE_107', 'PIE_127', 'VDA_4090', 'LIG_BOACM'} & set(kept)


@pytest.mark.parametrize(
    ('tipo', 'quota', 'kept'),
    [('TP', 800, True), ('TP', 799, False), ('TP', 0, False), ('THV', 2000, False)],
)
def test_a_rain_gauge_is_kept(tipo, quota, kept):
    listed = entries()
    entry = next(e for e in listed if e['IDRETE_CODSTAZ'] == 'PIE_107')
    entry |= {'TIPO': tipo, 'QUOTA': quota}
    codes = [e['IDRETE_CODSTAZ'] for e in arpa.kept_stations(json.dumps(listed))]
    assert ('PIE_107' in codes) is kept


@pytest.mark.parametrize('quota', [None, '', 0.0])
def test_a_station_without_altitude_is_kept(quota):
    listed = entries()
    next(e for e in listed if e['IDRETE_CODSTAZ'] == 'PIE_107')['QUOTA'] = quota
    kept = arpa.kept_stations(json.dumps(listed))
    entry = next(e for e in kept if e['IDRETE_CODSTAZ'] == 'PIE_107')
    assert arpa.station_of(entry).elevation is None


def test_every_field_of_the_list_is_found_again(session):
    listed = arpa.kept_stations(content('stations'))
    store.save_stations(session, [arpa.station_of(e) for e in listed])
    lon = func.ST_X(func.ST_Transform(WeatherStation.geom, 4326))
    lat = func.ST_Y(func.ST_Transform(WeatherStation.geom, 4326))
    for entry in listed:
        station, x, y = session.execute(
            select(WeatherStation, lon, lat).where(
                WeatherStation.id == f'arpa_piemonte:{entry["IDRETE_CODSTAZ"]}'
            )
        ).one()
        columns = {
            'IDRETE': station.network,
            'IDRETE_CODSTAZ': station.code,
            'CODSTAZ': station.code.split('_', 1)[1],
            'DENOMINAZIONE': station.name,
            'LON': pytest.approx(x),
            'LAT': pytest.approx(y),
            'QUOTA': station.elevation,
        }
        for name, value in entry.items():
            if value not in (None, ''):
                assert value == columns.get(name, station.extra.get(name)), name


def test_station_of_each_network(session):
    save_list(session)
    pie = session.get(WeatherStation, 'arpa_piemonte:PIE_001')
    assert (pie.provider, pie.code, pie.network) == ('arpa_piemonte', 'PIE_001', 'PIE')
    assert (pie.name, pie.country, pie.elevation) == ('Colle Lombarda', 'IT', 2305)
    assert pie.sensors == [
        'humidity',
        'precipitation',
        'snow_depth',
        'temperature',
        'wind',
    ]
    assert pie.kind == 'automatic'
    assert pie.metadata_url == 'https://www.meteo3r.it/?codstaz=PIE_001'
    assert pie.extra['NOTE_STAZ'].startswith('Dati neve annullati')
    assert (pie.attribution, pie.license) == arpa.NETWORKS['PIE']
    lig = session.get(WeatherStation, 'arpa_piemonte:LIG_ALTOM')
    assert lig.attribution == 'Arpal - Regione Liguria, via Arpa Piemonte'
    vda = session.get(WeatherStation, 'arpa_piemonte:VDA_1040')
    assert "Valle d'Aosta, via Arpa Piemonte" in vda.attribution
    # each network under its own licence, not the one of Piemonte
    assert (lig.license, vda.license) == ('CC BY', 'CC BY 4.0')


def test_a_network_can_be_left_out(monkeypatch):
    monkeypatch.setattr(arpa, 'NETWORKS', {'PIE': arpa.NETWORKS['PIE']})
    kept = arpa.kept_stations(content('stations'))
    assert {e['IDRETE'] for e in kept} == {'PIE'}


@pytest.mark.parametrize(
    'broken',
    [
        b'<html>down</html>',
        b'{}',
        b'[]',
        json.dumps([e for e in entries() if e['IDRETE'] != 'VDA']).encode(),
        json.dumps([{'IDRETE_CODSTAZ': 'PIE_001'}]).encode(),
    ],
)
def test_a_broken_list_fails(broken):
    with pytest.raises((ValueError, KeyError)):
        arpa.kept_stations(broken)


def test_a_list_cut_short_fails(monkeypatch):
    monkeypatch.undo()
    with pytest.raises(ValueError, match='snow stations'):
        arpa.kept_stations(content('stations'))


def test_a_halved_network_fails():
    before = ['PIE_1', 'PIE_2', 'PIE_3', 'VDA_1']
    arpa._check_not_halved(before, ['PIE_1', 'PIE_2', 'VDA_1'])
    with pytest.raises(ValueError, match='1 stations of PIE, 3 before'):
        arpa._check_not_halved(before, ['PIE_1', 'VDA_1'])
    with pytest.raises(ValueError, match='1 snow stations of PIE, 3 before'):
        arpa._check_not_halved(before, ['PIE_1', 'VDA_1'], 'snow ')


# the times


def utc(*labels):
    return [t and t.strftime('%d %H:%M') for t in arpa.utc_times(labels)]


def test_times_in_winter_and_summer():
    assert utc('2026-12-24 20:30') == ['24 19:30']
    assert utc('2027-07-14 20:30') == ['14 18:30']


def test_the_hour_skipped_in_spring():
    labels = ('2027-03-28 01:30', '2027-03-28 02:00', '2027-03-28 03:00')
    assert utc(*labels) == ['28 00:30', None, '28 01:00']


def test_the_hour_repeated_in_autumn():
    labels = [
        f'2027-10-31 {t}'
        for t in ('01:30', '02:00', '02:30', '02:00', '02:30', '03:00')
    ]
    expected = ['23:30', '00:00', '00:30', '01:00', '01:30', '02:00']
    assert [t[3:] for t in utc(*labels)] == expected
    # a file starting in the repeated hour: its second time
    assert utc('2027-10-31 02:30', '2027-10-31 03:00') == ['31 01:30', '31 02:00']
    # and ending in it: the first one
    assert utc('2027-10-31 01:30', '2027-10-31 02:00') == ['30 23:30', '31 00:00']


def test_a_value_at_a_skipped_time_fails():
    data = {
        'IDRETE_CODSTAZ': 'PIE_001',
        'DATI': {'DATA_ORA': ['2027-03-28 02:00'], 'T': [None]},
    }
    # an empty row there is nothing
    assert arpa.parse_observations('PIE_001', json.dumps(data))[0] == []
    data['DATI']['T'] = [1.0]
    with pytest.raises(ValueError, match='does not exist'):
        arpa.parse_observations('PIE_001', json.dumps(data))


def test_an_hour_behind_in_summer_fails():
    last = datetime(2027, 7, 14, 18, 0, tzinfo=UTC)
    arpa.check_clock('PIE_001', last, 'Wed, 14 Jul 2027 18:02:35 GMT')
    arpa.check_clock('PIE_001', last, 'Wed, 14 Jul 2027 18:45:00 GMT')
    with pytest.raises(ValueError, match='may not follow'):
        arpa.check_clock('PIE_001', last, 'Wed, 14 Jul 2027 19:02:35 GMT')
    # in winter both clocks agree: a late file is only late
    winter = datetime(2026, 12, 24, 18, 0, tzinfo=UTC)
    arpa.check_clock('PIE_001', winter, WRITTEN)


def test_the_summer_check_is_for_piemonte(session):
    save_list(session)
    for code, fails in (('PIE_001', True), ('VDA_1040', False)):
        data = document(code)
        data['DATI'] = {'DATA_ORA': ['2026-10-01 12:00'], 'T': [10.0]}
        written = 'Thu, 01 Oct 2026 11:02:00 GMT'
        if fails:
            with pytest.raises(ValueError, match='may not follow'):
                store_file(session, code, data, written)
        else:
            store_file(session, code, data, written)


def test_times_ahead_fail(session):
    save_list(session)
    data = document('PIE_001')
    data['DATI'] = {'DATA_ORA': ['2026-12-24 22:00'], 'T': [1.0]}
    with pytest.raises(ValueError, match='in the future'):
        store_file(session, 'PIE_001', data)


# the observations

SERIES = {
    'HS': 'snow_depth',
    'T': 'temperature',
    'RH': 'humidity',
    'P_1H': 'precipitation_1h',
    'DD': 'wind_direction',
    'DDR': 'wind_gust_direction',
    'VV': 'wind_speed',
    'VVR': 'wind_gust',
}


def paris(label):
    return datetime.fromisoformat(label).replace(tzinfo=arpa.TZ).astimezone(UTC)


@pytest.mark.parametrize('code', FILES)
def test_every_value_of_a_file_is_found_again(session, code):
    save_list(session)
    store_file(session, code)
    stored = rows(session, code)
    series = document(code)['DATI']
    found = 0
    for i, label in enumerate(series['DATA_ORA']):
        for name, values in series.items():
            if name in ('DATA_ORA', 'DATA_ORA_HS_V', 'HS_V', 'I', 'I_STATO'):
                continue
            row = stored.get(paris(label))
            value = values[i]
            if value is None:
                # no measure: null, never 0
                if row is not None and name in SERIES:
                    assert getattr(row, SERIES[name]) is None
                continue
            if name in ('VV', 'VVR'):
                assert round(getattr(row, SERIES[name]) * 3.6, 1) == value
            elif name in SERIES:
                assert getattr(row, SERIES[name]) == pytest.approx(value)
            else:
                assert row.extra[name] == value
            found += 1
    assert found
    checked = zip(series.get('DATA_ORA_HS_V', []), series.get('HS_V', []), strict=True)
    for label, value in checked:
        if value is not None:
            assert stored[paris(label)].snow_depth_checked == value


def test_a_row(session):
    save_list(session)
    store_file(session, 'PIE_001')
    row = rows(session, 'PIE_001')[datetime(2026, 12, 24, 19, 0, tzinfo=UTC)]
    assert row.temperature is not None
    assert set(row.extra) == {'P_3H', 'P_24H'}
    station = session.get(WeatherStation, 'arpa_piemonte:PIE_001')
    assert station.latest['snow_depth_checked'] == {
        'value': 45,
        'time': '2026-12-24T07:00:00+00:00',
    }


def test_rain_totals_without_their_hour_are_kept(session):
    save_list(session)
    store_file(session, 'VDA_1040')
    series = document('VDA_1040')['DATI']
    alone = [
        label
        for label, one, day in zip(
            series['DATA_ORA'], series['P_1H'], series['P_24H'], strict=True
        )
        if one is None and day is not None
    ]
    assert alone
    stored = rows(session, 'VDA_1040')
    assert 'P_24H' in stored[paris(alone[0])].extra


def test_a_checked_depth_before_the_window_keeps_the_row(session):
    save_list(session)
    # stored by an earlier fetch, when that time was in the window
    moment = datetime(2026, 12, 18, 7, 0, tzinfo=UTC)
    earlier = Observation(
        'arpa_piemonte:PIE_001',
        moment,
        snow_depth=44,
        temperature=-7,
        extra={'P_3H': 0.0},
    )
    store.save_observations(session, [earlier])
    store_file(session, 'PIE_001')
    row = rows(session, 'PIE_001')[moment]
    assert (row.snow_depth_checked, row.snow_depth, row.temperature) == (43, 44, -7)
    assert row.extra == {'P_3H': 0.0}
    # a time never stored: the checked depth alone
    other = rows(session, 'PIE_001')[moment + timedelta(days=1)]
    assert (other.snow_depth_checked, other.snow_depth) == (47, None)


def test_a_checked_depth_on_an_empty_row_keeps_the_stored_one(session):
    save_list(session)
    data = document('PIE_001')
    moment = datetime(2026, 12, 24, 7, 0, tzinfo=UTC)
    store_file(session, 'PIE_001')
    before = rows(session, 'PIE_001')[moment].temperature
    assert before is not None
    series = data['DATI']
    i = series['DATA_ORA'].index('2026-12-24 08:00')
    for name, values in series.items():
        if name not in ('DATA_ORA', 'DATA_ORA_HS_V', 'HS_V'):
            values[i] = None
    store_file(session, 'PIE_001', data)
    row = rows(session, 'PIE_001')[moment]
    assert (row.temperature, row.snow_depth_checked) == (before, 45)


def test_snow_blanked_in_summer_is_null(session):
    save_list(session)
    data = document('PIE_001')
    data['DATI']['HS'] = [None] * len(data['DATI']['DATA_ORA'])
    data['DATI']['HS_V'] = [None] * len(data['DATI']['HS_V'])
    store_file(session, 'PIE_001', data)
    stored = rows(session, 'PIE_001').values()
    assert stored
    assert {(row.snow_depth, row.snow_depth_checked) for row in stored} == {
        (None, None)
    }
    station = session.get(WeatherStation, 'arpa_piemonte:PIE_001')
    assert 'snow_depth' not in station.latest


def test_values_without_a_column_go_to_extra(session):
    save_list(session)
    data = document('PIE_001')
    data['DATI'] = {
        'DATA_ORA': ['2026-12-24 20:00'],
        'T': ['n.d.'],
        'DD': [12.5],
        'PRES': [987.0],
        'I': [None],
        'RH': [140.0],
    }
    store_file(session, 'PIE_001', data)
    [row] = rows(session, 'PIE_001').values()
    assert row.extra == {'T': 'n.d.', 'DD': 12.5, 'PRES': 987.0}
    assert (row.temperature, row.wind_direction, row.humidity) == (None, 12, 140)
    assert row.suspect == ['humidity']


def test_a_station_without_data(session):
    data = {'IDRETE_CODSTAZ': 'PIE_001', 'DATI': {}}
    assert store_file(session, 'PIE_001', data).published is False


@pytest.mark.parametrize(
    'change',
    [
        {'IDRETE_CODSTAZ': 'PIE_002'},
        {'DATI': None},
        {'DATI': {'T': [1.0]}},
        {'DATI': {'DATA_ORA': ['2026-12-24 20:00'], 'T': []}},
        {'DATI': {'DATA_ORA': ['24/12/2026 20:00'], 'T': [1.0]}},
        {'DATI': {'DATA_ORA': [], 'DATA_ORA_HS_V': ['2026-12-24 08:00']}},
    ],
)
def test_an_unexpected_file_fails(change):
    data = {**document('PIE_001'), **change}
    with pytest.raises((ValueError, KeyError)):
        arpa.parse_observations('PIE_001', json.dumps(data))


# fetching


def test_fetch_is_conditional():
    harvester = arpa.ArpaPiemonteObservationsHarvester()
    answer = response(b'{}', ETag='"v2"', **{'Last-Modified': WRITTEN})
    with patch.object(arpa.requests, 'get', return_value=answer) as get:
        fetched = harvester.fetch('PIE_001', State(etag='"v1"'))
    assert get.call_args.args[0] == harvester.url('PIE_001')
    assert get.call_args.args[0].endswith('/misure/misure_PIE_001.json')
    assert get.call_args.kwargs['headers']['If-None-Match'] == '"v1"'
    assert (fetched.etag, fetched.last_modified) == ('"v2"', WRITTEN)
    with patch.object(arpa.requests, 'get', return_value=response(b'', 304)):
        with pytest.raises(NotModified):
            harvester.fetch('PIE_001', State())
    for status in (404, 500):
        with patch.object(arpa.requests, 'get', return_value=response(b'', status)):
            with pytest.raises(requests.HTTPError):
                harvester.fetch('PIE_001', State())


def answers(url, **kwargs):
    if url == arpa.LIST_URL:
        return response(content('stations'), ETag='"list"')
    code = url.rsplit('misure_', 1)[1].removesuffix('.json')
    if code in FILES:
        return response(content(code), **{'Last-Modified': WRITTEN})
    return response(b'', 404)


def sources(session):
    session.expire_all()
    return {s.id: s for s in session.scalars(select(HarvestSource))}


def test_harvested_by_the_runner(harvest_session, clock):  # noqa: F811
    clock.now = NOW
    harvesters = [
        arpa.ArpaPiemonteStationsHarvester(),
        arpa.ArpaPiemonteObservationsHarvester(),
    ]
    list_id = 'weather.arpa_piemonte.stations:list'
    with patch.object(arpa.requests, 'get', side_effect=answers) as get:
        runner.harvest_tick(all_harvesters=harvesters, workers=1)
        # the first run: the list only
        assert get.call_count == 1
        listed = sources(harvest_session)[list_id]
        state = deepcopy(listed.state)
        codes = state['codes']
        assert (listed.error_count, listed.last_error) == (0, None)
        clock.now += runner.SYNC_EVERY
        runner.harvest_tick(all_harvesters=harvesters, workers=1)
    found = sources(harvest_session)
    prefix = 'weather.arpa_piemonte.observations:'
    assert set(found) == {list_id, *(prefix + code for code in codes)}
    assert get.call_count == 1 + min(len(codes), 10)
    assert found[prefix + 'PIE_001'].error_count == 0
    assert rows(harvest_session, 'PIE_001')

    # a broken list: nothing is disabled, the state of the last good one stays
    found[list_id].next_run_at = clock.now
    harvest_session.commit()
    with patch.object(arpa.requests, 'get', return_value=response(b'[]')):
        clock.now += runner.SYNC_EVERY
        runner.harvest_tick(all_harvesters=harvesters[:1], workers=1)
    runner.sync_sources(harvest_session, harvesters)
    found = sources(harvest_session)
    assert found[list_id].error_count == 1
    assert found[list_id].state == state
    assert not [s for s in found.values() if s.disabled_at]


def test_switched_off_by_default():
    root = Path(arpa.__file__).parents[2]
    # said "false": an empty value would follow harvest.enabled, on in production
    defaults = dict(
        line.split('=', 1)
        for line in (root / 'config' / 'env.default').read_text().splitlines()
        if '=' in line and not line.startswith('#')
    )
    default = defaults['harvest_weather_arpa_piemonte_enabled']
    assert default == '"false"'
    key = 'harvest.weather.arpa_piemonte.enabled'
    line = f'{key} = {{harvest_weather_arpa_piemonte_enabled}}'
    assert line in (root / 'common.ini.in').read_text().splitlines()
    settings = {'harvest.enabled': 'true', key: default.strip('"')}
    names = [h.name for h in runner.harvesters()]
    for name in (
        'weather.arpa_piemonte.stations',
        'weather.arpa_piemonte.observations',
        'weather.arpa_piemonte.archive',
    ):
        assert name in names
        assert not runner.harvest_enabled(settings, name)


def test_the_spread_of_the_requests():
    harvester = arpa.ArpaPiemonteObservationsHarvester()
    assert harvester.requests_per_minute == 10
    assert harvester.keep_payloads_days == 7
    assert harvester.host('PIE_001') == 'staticm3r.arpa.piemonte.it'
