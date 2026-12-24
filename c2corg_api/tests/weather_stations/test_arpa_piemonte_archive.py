"""The backfill of the days from the daily archive of ARPA Piemonte."""

from datetime import date
from unittest.mock import Mock, patch

import requests
from sqlalchemy import func, select

from c2corg_api.models.weather_station import WeatherObservationDay
from c2corg_api.weather_stations import arpa_piemonte_archive as archive
from c2corg_api.weather_stations import store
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
}


def record(day, hs=None, hn=None, tmin=None, tmax=None):
    return {'data': day, 'hs': hs, 'hn': hn, 'tmin': tmin, 'tmax': tmax}


def test_the_station_of_the_archive():
    assert archive.point_of(STATION, 7.14333, 45.29806, [ENTRY]) == 'PIE-001019-900'
    for other in (
        {**ENTRY, 'codice_stazione': '005'},
        # the same code elsewhere, or higher
        {**ENTRY, 'latitudine_n_wgs84_d': 45.31},
        {**ENTRY, 'quota_stazione': 2500},
    ):
        assert archive.point_of(STATION, 7.14333, 45.29806, [other]) is None


def test_the_row_of_a_day():
    row = archive.day_of('s', record('2026-01-09', hs=63.0, hn=26.0))
    assert (row['day'], row['source']) == (date(2026, 1, 9), 'archive')
    assert (row['snow_depth'], row['new_snow_24h']) == (63, 26)
    assert row['temperature_min'] is None
    assert archive.day_of('s', record('2026-01-09')) is None
    row = archive.day_of('s', record('2026-01-09', hs=-5.0, hn=0.0))
    assert (row['snow_depth'], row['new_snow_24h']) == (None, 0)
    assert row['extra'] == {'hs': -5.0}


def answer(results, next_page=None):
    response = Mock()
    response.json.return_value = {'results': results, 'next': next_page}
    return response


def days(session):
    session.expire_all()
    query = select(WeatherObservationDay).order_by(WeatherObservationDay.day)
    return [(d.day.day, d.source, d.snow_depth) for d in session.scalars(query)]


def test_a_failed_station_is_left_for_later(session):
    store.save_stations(session, [STATION])

    def get(url, params=None, **kwargs):
        if 'stazione_nivologica' in url:
            return answer([ENTRY])
        raise requests.Timeout('slow')

    with patch.object(archive.requests, 'get', side_effect=get):
        count = archive.backfill(session, progress=lambda line: None, pause=0)
    assert (count['stations'], count['failed']) == (0, 1)
    assert days(session) == []


def test_backfill(session):
    store.save_stations(session, [STATION])
    # computed from observations: without and with a new snow of their own
    for day, new_snow in ((date(2026, 1, 2), None), (date(2026, 1, 4), 7)):
        session.add(
            WeatherObservationDay(
                station_id=STATION.id,
                day=day,
                snow_depth=10,
                observations=48,
                new_snow_24h=new_snow,
            )
        )
    session.flush()
    first = [
        record('2026-01-01', hs=1.0),
        record('2026-01-02', hs=2.0, hn=5.0, tmin=-9.0),
        record('2026-01-04', hs=4.0, hn=9.0),
    ]

    def get(url, params=None, **kwargs):
        if 'stazione_nivologica' in url:
            return answer([ENTRY])
        if 'page=2' in url:
            return answer([record('2026-01-03', hs=3.0)])
        assert params == {'fk_id_punto_misura_nivo': 'PIE-001019-900'}
        return answer(first, url.replace('https:', 'http:') + '?page=2')

    with patch.object(archive.requests, 'get', side_effect=get):
        count = archive.backfill(session, progress=lambda line: None, pause=0)
        again = archive.backfill(session, progress=lambda line: None, pause=0)
    assert count == {'stations': 1, 'unmatched': 0, 'failed': 0, 'days': 3}
    no_extra = select(func.count()).where(WeatherObservationDay.extra.is_(None))
    assert session.scalar(no_extra) == 4
    assert again['days'] == 0
    # the days computed from the observations stay
    assert days(session) == [
        (1, 'archive', 1),
        (2, 'observations', 10),
        (3, 'archive', 3),
        (4, 'observations', 10),
    ]
    # only their empty new snow is filled
    filled = session.get(WeatherObservationDay, (STATION.id, date(2026, 1, 2)))
    assert (filled.new_snow_24h, filled.temperature_min) == (5, None)
    assert filled.observations == 48
    kept = session.get(WeatherObservationDay, (STATION.id, date(2026, 1, 4)))
    assert kept.new_snow_24h == 7
