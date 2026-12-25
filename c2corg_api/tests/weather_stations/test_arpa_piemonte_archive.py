"""The days of the daily archive of ARPA Piemonte, and their harvester."""

from datetime import date
from unittest.mock import Mock, patch

import pytest
import requests
from sqlalchemy import select

from c2corg_api.harvest.harvester import State
from c2corg_api.models.weather_station import WeatherObservationDay
from c2corg_api.weather_stations import arpa_piemonte_archive as archive
from c2corg_api.weather_stations import days, store
from c2corg_api.weather_stations.model import Station

STATION = Station(
    provider='arpa_piemonte',
    code='PIE_004',
    network='PIE',
    name='Rifugio Gastaldi',
    country='IT',
    lon=7.14333,
    lat=45.29806,
    elevation=2659,
    attribution='Arpa Piemonte',
    license='CC BY 4.0',
)
ENTRY = {
    'codice_stazione': '004',
    'longitudine_e_wgs84_d': 7.14333,
    'latitudine_n_wgs84_d': 45.29806,
    'quota_stazione': 2659,
    'fk_id_punto_misura_nivo': 'https://x/punti_misura_nivo/PIE-001019-900/',
    'fk_id_punto_misura_meteo': 'https://x/meteo/PIE-001019-900/?format=json',
}
KEY = 'fk_id_punto_misura_nivo'


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(archive, 'PAUSE', 0)
    monkeypatch.setattr(archive, '_lists', {})
    monkeypatch.setattr(days, 'now', lambda: days.start_of(date(2026, 12, 24)))


def test_the_station_of_the_archive():
    assert archive.point_of(STATION, 7.14333, 45.29806, [ENTRY], KEY) == (
        'PIE-001019-900'
    )
    meteo = 'fk_id_punto_misura_meteo'
    assert archive.point_of(STATION, 7.14333, 45.29806, [ENTRY], meteo) == (
        'PIE-001019-900'
    )
    for other in (
        {**ENTRY, 'codice_stazione': '005'},
        # the same code elsewhere, or higher
        {**ENTRY, 'latitudine_n_wgs84_d': 45.31},
        {**ENTRY, 'quota_stazione': 2500},
    ):
        assert archive.point_of(STATION, 7.14333, 45.29806, [other], KEY) is None


def test_the_rows_of_the_days():
    nivo = [
        {'data': '2026-01-09', 'hs': 63.0, 'hn': 26.0, 'tmin': -20.0},
        {'data': '2026-01-10', 'hs': -5.0, 'hn': None},
        {'data': '2026-01-11', 'hs': None},
    ]
    meteo = [
        {
            'url': 'https://x',
            'data': '2026-01-09',
            'tmedia': -12.8,
            'tmin': -13.6,
            'vmedia': 8.6,
            'vraffica': 32.9,
            'settore_prevalente': 'WNW',
            'tempo_permanenza': 720,
            'durata_calma': 0,
            'rtot': 2.7,
        }
    ]
    first, second = archive.days_of('s', {'nivo': nivo, 'meteo': meteo})
    assert (first['day'], first['source']) == (date(2026, 1, 9), 'archive')
    assert (first['snow_depth'], first['new_snow_24h']) == (63, 26)
    # the weather wins over the snow
    assert first['temperature_min'] == -13.6
    assert (first['wind_speed_mean'], first['wind_gust_max']) == (8.6, 32.9)
    assert (first['wind_direction_main'], first['wind_direction_main_share']) == (
        292.5,
        50,
    )
    assert first['wind_calm_share'] == 0
    assert first['extra'] == {'rtot': 2.7}
    assert (second['snow_depth'], second['extra']) == (None, {'hs': -5.0})


def stored(session, number):
    session.expire_all()
    return session.get(WeatherObservationDay, (STATION.id, date(2026, 1, number)))


def save(session, *records):
    return archive.save_days(
        session, archive.days_of(STATION.id, {'nivo': list(records)})
    )


def computed(number, observations, depth):
    return {
        'station_id': STATION.id,
        'day': date(2026, 1, number),
        'source': 'observations',
        'observations': observations,
        'snow_depth': depth,
    }


def test_the_days_computed_stay_unless_partial(db_session):
    store.save_stations(db_session, [STATION])
    days.save_days(db_session, [computed(1, 48, 10), computed(2, 5, 10)])
    records = [
        {'data': f'2026-01-0{n}', 'hs': 20.0, 'hn': 5.0, 'tmin': -9.0} for n in (1, 2)
    ]
    assert save(db_session, *records) == 2
    assert save(db_session, *records) == 0
    full = stored(db_session, 1)
    # only its empty new snow is filled
    assert (full.source, full.snow_depth, full.new_snow_24h) == ('observations', 10, 5)
    assert full.temperature_min is None
    partial = stored(db_session, 2)
    assert (partial.source, partial.snow_depth, partial.temperature_min) == (
        'archive',
        20,
        -9,
    )
    # the job computes the partial day again: the archive stays
    assert days.save_days(db_session, [computed(2, 5, 10)]) == 0
    assert days.save_days(db_session, [computed(2, 30, 11)]) == 1
    assert stored(db_session, 2).snow_depth == 11


def answer(results, next_page=None):
    response = Mock()
    response.json.return_value = {'results': results, 'next': next_page}
    return response


def test_harvest_of_a_station(harvest_session):
    store.save_stations(harvest_session, [STATION])
    harvest_session.commit()
    asked = []

    def get(url, params=None, **kwargs):
        if 'stazione_' in url:
            return answer([ENTRY])
        if params:
            asked.append(params['data_min'])
        if 'nivo' in url:
            return answer([{'data': '2026-06-30', 'hs': 0.0}])
        if 'page=2' in url:
            return answer([{'data': '2026-12-22', 'tmedia': -2.0}])
        next_page = url.replace('https:', 'http:') + '?page=2'
        return answer([{'data': '2026-12-21', 'tmedia': -1.0}], next_page)

    harvester = archive.ArpaPiemonteArchiveHarvester()
    with patch.object(archive.requests, 'get', side_effect=get):
        payload = harvester.fetch('PIE_004', State())
        result = harvester.store(harvest_session, 'PIE_004', payload)
        assert result.published
        assert result.state == {'nivo': '2026-06-30', 'meteo': '2026-12-22'}
        assert asked == ['2025-01-01', '2025-01-01']
        # then from the last day of each, a month again
        asked.clear()
        harvester.fetch('PIE_004', State(data=result.state))
    assert asked == ['2026-05-31', '2026-11-22']
    query = select(WeatherObservationDay.day).order_by(WeatherObservationDay.day)
    assert [d.isoformat() for d in harvest_session.scalars(query)] == [
        '2026-06-30',
        '2026-12-21',
        '2026-12-22',
    ]


def test_a_refused_request_fails_the_station(harvest_session):
    store.save_stations(harvest_session, [STATION])
    harvest_session.commit()
    response = Mock()
    response.raise_for_status.side_effect = requests.HTTPError('429')
    with patch.object(archive.requests, 'get', return_value=response):
        # the runner records it and comes back later (backoff)
        with pytest.raises(requests.HTTPError):
            archive.ArpaPiemonteArchiveHarvester().fetch('PIE_004', State())
